"""DeFormer for the server (optional per-stem model "deformer"; needs torch>=2.6 and the deformer package).

Model: DeFormer M ("DeFormer: Latent-Based Music Source Separation Beyond Four Stems", Or Tal and
Yossi Adi, Meta; github.com/facebookresearch/DeFormer, CC-BY-NC 4.0, so used with credit, free,
never in anything paid). One pass gives 12 stems; vocals, drums and bass are used as they are and
Other is the other nine added together (piano, guitars, wind, pitched percussion, keys, sitar,
sfx, strings). A job that asks for "guitars" gets the acoustic and electric guitar slots as their own
stem, left out of its Other, so the stems add up to the same whole either way. Code pinned at COMMIT, weights checked against CKPT_SHA256 at image build.
Inference is the package's Separator (4 s windows, half overlap, Hann weights floored at 1e-2),
rewritten here to report progress, to run several windows per pass and to share a song's windows
between GPUs (stems(), part()); see grouped() for the one change to the network's forward."""
COMMIT = '479901744958475bca09d0c1e52ae088752fb056'
CKPT = 'deformer_m.pt'
CKPT_URL = 'https://huggingface.co/facebook/DeFormer/resolve/main/' + CKPT
CKPT_SHA256 = '71e7349625f591af13ecfb2a6dee3411f80609be7066bb278826ef0952d6f7ae'
CORE = ('vocals', 'drums', 'bass')
GROUPS = {'guitars': ('ac_guitar', 'e_guitar')}  # stems made of several slots, taken out of Other when asked for
OVERLAP = 0.5


def fetch_script(ckpt_dir):
    """Python source that downloads the weights and checks them (run at image build)."""
    return '\n'.join([
        'import hashlib,os,urllib.request as u',
        f'os.makedirs({ckpt_dir!r},exist_ok=True);p={ckpt_dir!r}+"/"+{CKPT!r};u.urlretrieve({CKPT_URL!r},p)',
        'h=hashlib.sha256()',
        'f=open(p,"rb")',
        'for b in iter(lambda:f.read(1<<20),b""): h.update(b)',
        f'assert h.hexdigest()=={CKPT_SHA256!r},"bad download: "+p'])


def grouped(model, group):
    """Replace model.forward with one that decodes the 12 stem slots `group` at a time.

    The stock forward decodes all 12 in one batch, which needs about 25 GB for one window and runs
    out of memory on a 24 GB GPU. The decoder treats each slot on its own and the per-slot readout
    picks its weights by slot index, so decoding in groups gives the same stems (checked: within
    bf16 rounding, 3e-5)."""
    import torch
    import torch.nn.functional as F
    from deformer.model.blocks import PerSlotReadout

    def fwd(mix):
        B, _, L = mix.shape
        spec = model._stft(F.pad(mix, (0, model.cfg.stft_padding())))
        outs = []
        with model._body_autocast(spec):
            latent, levels = model._encode(spec)
            slots = model.bottleneck(latent)                          # [B, K, Fr, T, C]
            for k0 in range(0, model.n_slots, group):
                g = min(model.n_slots, k0 + group) - k0
                x = slots[:, k0:k0 + g].permute(0, 1, 4, 2, 3).flatten(0, 1)
                for fusion, up, (skip, sizes, sizes_in) in zip(model.fusions, model.upsamplers, reversed(levels)):
                    x = fusion(x, skip.repeat_interleave(g, dim=0))
                    if isinstance(up, PerSlotReadout):
                        xs = x.view(-1, g, *x.shape[1:])
                        x = torch.stack([up.slots[k0 + j](xs[:, j], sizes, sizes_in) for j in range(g)], 1).flatten(0, 1)
                    else:
                        x = up(x, sizes, sizes_in)
                outs.append(model._istft(x, B)[..., :L].float())
        return torch.cat(outs, 1)                                     # [B, K, C, L]
    model.forward = fwd


def load(device, ckpt_dir):
    import torch
    from deformer.inference import load_model
    m = load_model(f'{ckpt_dir}/{CKPT}', device)
    mem = torch.cuda.get_device_properties(0).total_memory / 2 ** 30 if str(device).startswith('cuda') else 0
    grouped(m, 12 if mem > 32 else 4)   # one window peaks at about 25 GB with 12 slots at once, 15 GB with 4
    m.batch = 2 if mem > 70 else 1      # windows per pass on an 80 GB A100 (3 ran out); one fewer on running out of memory
    return m


def windows(N, seg):
    """Start of every 4 s window over N samples: half overlap, the last one flush with the end."""
    hop = max(1, int(round(seg * (1 - OVERLAP))))
    starts = list(range(0, max(N - seg, 0) + 1, hop))
    if starts[-1] + seg < N:
        starts.append(N - seg)
    return starts


def rows_for(cfg, want):
    """Slot indices summed into each wanted stem. 'other' = every slot that no other stem could
    claim: not vocals, drums or bass, nor in a group (guitars) that is wanted too."""
    idx = {s: i for i, s in enumerate(cfg.sources)}
    out = set(CORE).union(*(GROUPS[s] for s in want if s in GROUPS))
    return [[i for k, i in idx.items() if k not in out] if s == 'other'
            else [idx[k] for k in GROUPS.get(s, (s,))] for s in want]


def accumulate(x, starts, rows, model, device, progress=None):
    """x: (2, span) tensor at the model rate; starts: window starts within x.
    -> (acc (len(rows), 2, span), norm (span)): the Hann-weighted sums of the windows' stems and the
    sum of the weights. Sums from any split of the windows add up to those of the whole song, so
    the stems divided out at the end are the same however the song was shared between GPUs."""
    import torch
    seg = model.cfg.segment_samples
    w = torch.hann_window(seg, periodic=True, device=device).clamp_min(1e-2)
    x = x.to(device)
    acc = torch.zeros(len(rows), 2, x.shape[-1], device=device)
    norm = torch.zeros(x.shape[-1], device=device)
    sel = [torch.tensor(r, device=device) for r in rows]
    i = 0
    with torch.no_grad():
        while i < len(starts):
            b = starts[i:i + model.batch]
            try:
                out = model(torch.stack([x[:, s:s + seg] for s in b]))    # [b, K, C, seg]
            except torch.OutOfMemoryError:
                if model.batch == 1:
                    raise
                torch.cuda.empty_cache()
                model.batch -= 1
                print('out of GPU memory: now', model.batch, 'window(s) per pass')
                continue
            for s, o in zip(b, out):
                acc[..., s:s + seg] += torch.stack([o.index_select(0, r).sum(0) for r in sel]) * w
                norm[s:s + seg] += w
            i += len(b)
            if progress:
                progress(i, len(starts))
    return acc, norm


def parts_for(seconds, most):
    """How many GPUs share a song: about one per 45 s, at most `most`; short sections stay on one."""
    return max(1, min(most, int(round(seconds / 45))))


def stems(mix, sr, want, model, device, progress=None, spawn=None, most=1):
    """mix: (2, n) float32 tensor -> {stem: (2, n) tensor} for the stems in want.
    spawn(chunk, starts, rows) -> handle with .get() -> (acc, norm) as numpy runs a share of the
    windows on another GPU; with it the song is shared between up to `most` GPUs."""
    import numpy as np
    import torch
    from torchaudio.functional import resample
    cfg = model.cfg
    n, seg = mix.shape[-1], cfg.segment_samples
    x = mix.float()
    x = resample(x, sr, cfg.sample_rate) if sr != cfg.sample_rate else x
    N = x.shape[-1]
    x = torch.nn.functional.pad(x, (0, max(0, seg - N)))
    starts, rows = windows(x.shape[-1], seg), rows_for(cfg, want)
    P = parts_for(N / cfg.sample_rate, most) if spawn else 1
    shares = [list(a) for a in np.array_split(np.array(starts), P) if len(a)]
    calls = []
    for sh in shares[1:]:
        a, b = int(sh[0]), int(sh[-1]) + seg
        chunk = x[:, a:b].cpu().numpy()
        try:
            calls.append((a, b, sh, spawn(chunk, [s - a for s in sh], rows)))
        except Exception as e:  # no second GPU: do that share here
            print('could not start a helper GPU, doing its share here:', repr(e))
            calls.append((a, b, sh, None))
    print(f'{len(starts)} windows on {len(shares)} GPU(s), {model.batch} per pass')
    # this GPU's own share fills the bar to 90% while the helpers work alongside; their results finish it
    tick = (lambda d, t: progress(9 * d, 10 * t)) if progress and calls else progress
    acc, norm = accumulate(x, shares[0], rows, model, device, tick)
    for a, b, sh, call in calls:
        got = None
        if call is not None:
            try:
                pa, pn = call.get()
                got = (torch.from_numpy(pa).to(device), torch.from_numpy(pn).to(device))
            except Exception as e:  # a helper failed: redo its share here
                print('a helper GPU failed, doing its share here:', repr(e))
        if got is None:
            got = accumulate(x[:, a:b], [s - a for s in sh], rows, model, device)
        acc[..., a:b] += got[0]
        norm[a:b] += got[1]
    y = (acc / norm.clamp_min(1e-8))[..., :N]
    res = {}
    for k, s in enumerate(want):
        v = y[k]
        v = resample(v, cfg.sample_rate, sr) if sr != cfg.sample_rate else v
        res[s] = v[..., :n]
    return res


def part(chunk, starts, rows, model, device):
    """A helper GPU's share: (acc, norm) as numpy for windows `starts` of `chunk`."""
    import torch
    acc, norm = accumulate(torch.from_numpy(chunk), starts, rows, model, device)
    return acc.cpu().numpy(), norm.cpu().numpy()


def run(body, sr, n, plan, scale, model, device, progress=None, spawn=None, most=1):
    """One job: every stem in plan (all 'deformer') from one DeFormer pass, in the usual result format."""
    import time
    import torch
    from sep_core import decode_upload, encode_result
    t0 = time.time()
    mix = torch.from_numpy(decode_upload(body, n, scale)).to(device)
    print(f'input: {n} frames at {sr} Hz on {device}, plan {plan}')
    out = stems(mix, sr, list(plan), model, device, progress, spawn, most)
    gpu = str(device).startswith('cuda')
    return encode_result({s: out[s].float().cpu().numpy() for s in plan}, sr,
                         {'provider': 'CUDAExecutionProvider' if gpu else 'CPU', 'version': 3,
                          'secs': round(time.time() - t0, 2)}, models=plan)
