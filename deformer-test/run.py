"""One-off quality test: can DeFormer split the Demucs "Other" stem into extra stems?

Not part of the site or the separation server. Run by .github/workflows/deformer-test.yml:
  modal run deformer-test/run.py --out results.tar
Song links come from the DEFORMER_SONGS repo secret (one Google Drive share link per line);
without it a synthetic test signal is used (dry run). Nothing here prints song names or links;
the workflow encrypts the results before uploading them.
"""
import io, json, os, re, subprocess, tarfile, time
import modal

DEFORMER_COMMIT = '479901744958475bca09d0c1e52ae088752fb056'
CKPT = {  # name -> sha256 from huggingface.co/facebook/DeFormer checksums.sha256
    'deformer_s': 'b29e871046261030f0d8a589d7d5f6db57b5779897cd9c0c4ede0c9f18dd2718',
    'deformer_m': '71e7349625f591af13ecfb2a6dee3411f80609be7066bb278826ef0952d6f7ae',
}
CLIP_S = 3600        # whole songs (cut to the loudest stretch only if longer)
SR = 44100
CORE = ['vocals', 'drums', 'bass']

def _fetch_ckpts():
    import hashlib, urllib.request
    os.makedirs('/ckpt', exist_ok=True)
    for n, h in CKPT.items():
        p = f'/ckpt/{n}.pt'
        urllib.request.urlretrieve(f'https://huggingface.co/facebook/DeFormer/resolve/main/{n}.pt', p)
        d = hashlib.sha256(open(p, 'rb').read()).hexdigest()
        assert d == h, f'{n}: sha256 mismatch'

import pathlib, sys, base64
SERVER = pathlib.Path(__file__).resolve().parent.parent / 'server'
if modal.is_local():
    sys.path.insert(0, str(SERVER)); import roformer_core
    _ro = 'python -c "import base64;exec(base64.b64decode(\'%s\'))"' % base64.b64encode(
        roformer_core.fetch_script('/root/zf', '/torch-models').encode()).decode()
else:
    _ro = 'true'

image = (
    modal.Image.debian_slim(python_version='3.12')
    .apt_install('ffmpeg', 'git')
    .env({'TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD': '1', 'PYTORCH_CUDA_ALLOC_CONF': 'expandable_segments:True'})  # demucs 4.0.1 pickles need it on torch>=2.6
    .pip_install('torch==2.7.1', 'torchaudio==2.7.1', 'demucs==4.0.1', 'numpy==2.2.6', 'soundfile==0.13.1')
    .pip_install(f'git+https://github.com/facebookresearch/DeFormer@{DEFORMER_COMMIT}', extra_options='--no-deps')
    .run_commands('python -c "from demucs.pretrained import get_model; get_model(\'htdemucs_ft\')"')
    .pip_install('rotary-embedding-torch==0.9.2', 'beartype==0.23.1', 'einops==0.8.2', 'packaging')
    .run_commands(_ro)
    .run_function(_fetch_ckpts)
    .add_local_file(SERVER / 'roformer_core.py', '/root/roformer_core.py')
)
app = modal.App('deformer-test', image=image)

def _drive_id(s):
    m = re.search(r'/d/([A-Za-z0-9_-]{20,})', s) or re.search(r'id=([A-Za-z0-9_-]{20,})', s)
    return m.group(1) if m else None

def _load(link, i):
    import numpy as np, urllib.request
    raw = f'/tmp/in{i}'
    fid = _drive_id(link)
    url = f'https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t' if fid else link
    urllib.request.urlretrieve(url, raw)
    pcm = subprocess.run(['ffmpeg', '-v', 'error', '-i', raw, '-ac', '2', '-ar', str(SR), '-f', 'f32le', '-'],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(pcm, dtype='<f4').reshape(-1, 2).T.copy()
    assert x.shape[1] > SR // 2, f'song {i}: could not decode (is the link shared as "Anyone with the link"?)'
    return x

def _synthetic():
    import numpy as np
    t = np.arange(SR * 60) / SR
    rng = np.random.default_rng(0)
    pno = sum(np.sin(2 * np.pi * f * t) * np.exp(-3 * (t % 0.5)) for f in (262, 330, 392)) * .1
    gtr = np.sign(np.sin(2 * np.pi * 196 * t)) * .05
    kick = np.sin(2 * np.pi * 55 * t) * np.exp(-20 * (t % 0.5)) * .5
    x = pno + gtr + kick + .01 * rng.standard_normal(t.size)
    return np.stack([x, .9 * x]).astype('float32')

def _loudest(x, n):
    import numpy as np
    if x.shape[1] <= n:
        return x
    e = np.convolve((x ** 2).mean(0), np.ones(SR), 'valid')[::SR]   # 1 s energy, 1 s hop
    w = np.convolve(e, np.ones(n // SR), 'valid')
    s = int(w.argmax()) * SR
    return x[:, s:s + n]

def _db(a, b):
    import numpy as np
    return float(10 * np.log10((np.sum(a ** 2) + 1e-12) / (np.sum(b ** 2) + 1e-12)))

def _sdr(ref, est):
    return _db(ref, ref - est)

def _mp3(x):
    import numpy as np
    pk = float(np.abs(x).max())
    y = x / pk * 0.98 if pk > 0.98 else x   # stems can overshoot; never clip the listening copy
    return subprocess.run(['ffmpeg', '-v', 'error', '-f', 'f32le', '-ar', str(SR), '-ac', '2', '-i', '-',
                           '-b:a', '96k', '-f', 'mp3', '-'], input=np.ascontiguousarray(y.T).tobytes(),
                          capture_output=True, check=True).stdout

def _chunked(model, G):
    """Replace DeFormer.forward with one that decodes the K stem slots G at a time (same maths:
    the decoder is per-row, and the per-slot readout gets each slot's own weights by index).
    The stock forward decodes all 12 slots in one batch and runs out of memory on a 24 GB L4."""
    import torch, torch.nn.functional as F
    from deformer.model.blocks import PerSlotReadout
    def fwd(mix):
        B, _, L = mix.shape
        spec = model._stft(F.pad(mix, (0, model.cfg.stft_padding())))
        outs = []
        with model._body_autocast(spec):
            latent, levels = model._encode(spec)
            slots = model.bottleneck(latent)                          # [B, K, Fr, T, C]
            for k0 in range(0, model.n_slots, fwd.G):
                g = min(model.n_slots, k0 + fwd.G) - k0
                x = slots[:, k0:k0 + g].permute(0, 1, 4, 2, 3).flatten(0, 1)
                for fusion, up, (skip, sizes, sizes_in) in zip(model.fusions, model.upsamplers, reversed(levels)):
                    x = fusion(x, skip.repeat_interleave(g, dim=0))
                    if isinstance(up, PerSlotReadout):
                        xs = x.view(-1, g, *x.shape[1:])
                        x = torch.stack([up.slots[k0 + j](xs[:, j], sizes, sizes_in) for j in range(g)], 1).flatten(0, 1)
                    else:
                        x = up(x, sizes, sizes_in)
                outs.append(model._istft(x, B)[..., :L].float())
        return torch.cat(outs, 1)
    fwd.G = G
    model.forward = fwd
    return fwd

class Clock:
    def __init__(s, torch): s.t = torch
    def __enter__(s):
        s.t.cuda.synchronize(); s.t.cuda.reset_peak_memory_stats(); s.a = time.time(); return s
    def __exit__(s, *e):
        s.t.cuda.synchronize(); s.secs = time.time() - s.a; s.gb = s.t.cuda.max_memory_allocated() / 2 ** 30

@app.function(gpu='L4', cpu=4.0, memory=16384, timeout=1800, max_containers=6)
def one(k: int, link: str, n: str) -> tuple:
    """One song with one DeFormer model -> (metrics, {path: mp3 bytes}). Run in parallel by main()."""
    import numpy as np, torch
    from demucs.pretrained import get_model
    from demucs.apply import apply_model
    from deformer.inference import load_model, Separator
    dev = 'cuda'
    x = _loudest(_load(link, k) if link else _synthetic(), CLIP_S * SR)
    tag, files = f'song{k + 1}', {}
    r = {'song': k + 1, 'model': n, 'secs': round(x.shape[1] / SR, 1), 'gpu': torch.cuda.get_device_name(0)}
    # Demucs htdemucs_ft exactly as the server runs it (normalised input, shifts=1, overlap=.25)
    dm = get_model('htdemucs_ft').to(dev).eval()
    xt = torch.from_numpy(x)
    ref = xt.mean(0); m, sd = ref.mean(), ref.std()
    with Clock(torch) as c, torch.no_grad():
        d = apply_model(dm, ((xt - m) / sd)[None], shifts=1, split=True, overlap=0.25, device=dev)[0] * sd + m
    d = {s: d[i].numpy() for i, s in enumerate(dm.sources)}
    r['demucs'] = {'secs': round(c.secs, 1), 'gb': round(c.gb, 2), 'share_db': {s: round(_db(d[s], x), 1) for s in dm.sources}}
    del dm; torch.cuda.empty_cache()
    oth = d['other']
    if n == 'deformer_s':
        files[f'{tag}/mix.mp3'] = _mp3(x)
        files[f'{tag}/demucs_other.mp3'] = _mp3(oth)
    sep = Separator(load_model(f'/ckpt/{n}.pt', dev))
    _chunked(sep.model, 6)   # 6 slots at a time: 13.7 GB (S) / 14.9 GB (M) peak on an L4, from run 1
    names = sep.cfg.sources
    extra = [s for s in names if s not in CORE]
    r['stems'] = names
    for mode, inp in (('mix', x), ('other', oth)):
        with Clock(torch) as c:
            st = sep.separate(torch.from_numpy(np.ascontiguousarray(inp)), SR)
        st = {s: v.numpy() for s, v in st.items()}
        q = {'secs': round(c.secs, 1), 'gb': round(c.gb, 2), 'share_db': {s: round(_db(st[s], inp), 1) for s in names}}
        if mode == 'other':
            q['core_leak_db'] = round(_db(sum(st[s] for s in CORE), inp), 1)   # want very low
            q['recon_db'] = round(_sdr(inp, sum(st.values())), 1)             # want high
            files[f'{tag}/{n}_other_LEAK_vocals+drums+bass.mp3'] = _mp3(sum(st[s] for s in CORE))
        else:
            q['extra_vs_demucs_other_sdr'] = round(_sdr(oth, sum(st[s] for s in extra)), 1)
            q['core_vs_demucs_sdr'] = {s: round(_sdr(d[s], st[s]), 1) for s in CORE}
        for s in extra:
            if q['share_db'][s] > -30:
                files[f'{tag}/{n}_{mode}_{s}.mp3'] = _mp3(st[s])
        r[mode] = q
        print(f'{tag} {n} {mode}: {c.secs:.1f} s, {c.gb:.2f} GB', flush=True)
    return r, files

@app.function(gpu='A100-80GB', cpu=4.0, memory=32768, timeout=1800, max_containers=6)
def full(k: int, link: str, n: str) -> tuple:
    """Whole song: today's server stems (RoFormer vocals, Demucs drums/bass/other; once, with S)
    next to every DeFormer stem. -> (metrics, {path: mp3 bytes})"""
    import numpy as np, torch
    from deformer.inference import load_model, Separator
    dev = 'cuda'
    x = _loudest(_load(link, k) if link else _synthetic(), CLIP_S * SR)
    tag, files = f'song{k + 1}', {}
    r = {'song': k + 1, 'model': n, 'gpu': torch.cuda.get_device_name(0), 'dur': round(x.shape[1] / SR, 1)}
    if n == 'deformer_s':
        from demucs.pretrained import get_model
        from demucs.apply import apply_model
        import roformer_core
        files[f'{tag}/mix.mp3'] = _mp3(x)
        dm = get_model('htdemucs_ft').to(dev).eval()
        xt = torch.from_numpy(x); ref = xt.mean(0); m, sd = ref.mean(), ref.std()
        with torch.no_grad():
            d = apply_model(dm, ((xt - m) / sd)[None], shifts=1, split=True, overlap=0.25, device=dev)[0] * sd + m
        d = {s: d[i].numpy() for i, s in enumerate(dm.sources)}
        del dm; torch.cuda.empty_cache()
        ro = roformer_core.load(dev, '/root/zf', '/torch-models')
        v = roformer_core.vocals(xt.to(dev), SR, ro, dev).cpu().numpy()
        del ro; torch.cuda.empty_cache()
        today = {'vocals': v, 'drums': d['drums'], 'bass': d['bass'], 'other': d['other']}
        for s_, a in today.items():
            files[f'{tag}/today_{s_}.mp3'] = _mp3(a)
        r['today_share_db'] = {s_: round(_db(a, x), 1) for s_, a in today.items()}
        r['today_recon_db'] = round(_sdr(x, sum(today.values())), 1)
        r['today'] = {s_: a for s_, a in today.items()}  # removed below; used for agreement
    sep = Separator(load_model(f'/ckpt/{n}.pt', dev))
    _chunked(sep.model, 12)   # 80 GB: all 12 slots in one pass, like the stock forward
    names = sep.cfg.sources
    with Clock(torch) as c:
        st = sep.separate(torch.from_numpy(np.ascontiguousarray(x)), SR)
    st = {s_: v.numpy() for s_, v in st.items()}
    extra = sum(st[s_] for s_ in names if s_ not in CORE)
    r['secs'], r['gb'] = round(c.secs, 1), round(c.gb, 2)
    r['share_db'] = {s_: round(_db(st[s_], x), 1) for s_ in names}
    r['recon_db'] = round(_sdr(x, sum(st.values())), 1)
    for s_ in names:
        if r['share_db'][s_] > -30:
            files[f'{tag}/{n}_{s_}.mp3'] = _mp3(st[s_])
    files[f'{tag}/{n}_all-extras.mp3'] = _mp3(extra)
    if 'today' in r:
        t = r.pop('today')
        r['agree_sdr'] = {s_: round(_sdr(t[s_], st[s_]), 1) for s_ in CORE}
        r['agree_sdr']['other_vs_extras'] = round(_sdr(t['other'], extra), 1)
    print(f'{tag} {n} full mix: {c.secs:.1f} s, {c.gb:.2f} GB', flush=True)
    return r, files

@app.local_entrypoint()
def main(out: str = 'results.tar'):
    links = [l.strip() for l in os.environ.get('DEFORMER_SONGS', '').splitlines() if l.strip()]
    print(f'{len(links)} song link(s); dry run' if not links else f'{len(links)} song link(s)')
    jobs = [(k, l, n) for k, l in enumerate(links or ['']) for n in CKPT]
    res, files = [], {}
    for j, got in zip(jobs, full.starmap(jobs, return_exceptions=True)):
        if isinstance(got, Exception):
            print(f'song{j[0] + 1} {j[2]} failed: {type(got).__name__}: {str(got)[:300]}', flush=True)
            res.append({'song': j[0] + 1, 'model': j[2], 'error': type(got).__name__})
        else:
            res.append(got[0]); files.update(got[1])
    files['metrics.json'] = json.dumps({'clip_s': CLIP_S, 'runs': res}, indent=1).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as tf:
        for p, b in files.items():
            ti = tarfile.TarInfo(p); ti.size = len(b); tf.addfile(ti, io.BytesIO(b))
    open(out, 'wb').write(buf.getvalue())
