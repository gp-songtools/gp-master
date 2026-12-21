"""DeFormer for the server (optional per-stem model "deformer"; needs torch>=2.6 and the deformer package).

Model: DeFormer M ("DeFormer: Latent-Based Music Source Separation Beyond Four Stems", Or Tal and
Yossi Adi, Meta; github.com/facebookresearch/DeFormer, CC-BY-NC 4.0, so used with credit, free,
never in anything paid). One pass gives 12 stems; vocals, drums and bass are used as they are and
Other is the other nine added together (piano, guitars, wind, pitched percussion, keys, sitar,
sfx, strings). Code pinned at COMMIT, weights checked against CKPT_SHA256 at image build.
Inference is the package's Separator (4 s windows, half overlap, Hann weights floored at 1e-2),
rewritten here only to report progress; see grouped() for the one change to the network's forward."""
COMMIT = '479901744958475bca09d0c1e52ae088752fb056'
CKPT = 'deformer_m.pt'
CKPT_URL = 'https://huggingface.co/facebook/DeFormer/resolve/main/' + CKPT
CKPT_SHA256 = '71e7349625f591af13ecfb2a6dee3411f80609be7066bb278826ef0952d6f7ae'
CORE = ('vocals', 'drums', 'bass')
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
    big = str(device).startswith('cuda') and torch.cuda.get_device_properties(0).total_memory > 32 * 2 ** 30
    grouped(m, 12 if big else 4)   # peak for one window: about 25 GB with 12, 15 GB with 4 (measured on an A100 and an L4)
    return m


def stems(mix, sr, want, model, device, progress=None):
    """mix: (2, n) float32 tensor -> {stem: (2, n) tensor} for the stems in want ('other' = the nine extra slots)."""
    import torch
    from torchaudio.functional import resample
    cfg = model.cfg
    n = mix.shape[-1]
    x = mix.float()
    x = resample(x, sr, cfg.sample_rate) if sr != cfg.sample_rate else x
    seg = cfg.segment_samples
    N = x.shape[-1]
    x = torch.nn.functional.pad(x, (0, max(0, seg - N)))
    hop = max(1, int(round(seg * (1 - OVERLAP))))
    starts = list(range(0, max(x.shape[-1] - seg, 0) + 1, hop))
    if starts[-1] + seg < x.shape[-1]:
        starts.append(x.shape[-1] - seg)
    w = torch.hann_window(seg, periodic=True, device=x.device).clamp_min(1e-2)
    acc = torch.zeros(len(cfg.sources), 2, x.shape[-1], device=x.device)
    norm = torch.zeros(x.shape[-1], device=x.device)
    with torch.no_grad():
        for i, s in enumerate(starts):
            out = model(x[None, :, s:s + seg].to(device))[0].to(x.device)  # [K, C, seg]
            acc[..., s:s + seg] += out * w
            norm[s:s + seg] += w
            if progress:
                progress(i + 1, len(starts))
    y = (acc / norm.clamp_min(1e-8))[..., :N]
    idx = {s: i for i, s in enumerate(cfg.sources)}
    res = {}
    for s in want:
        v = y[[i for k, i in idx.items() if k not in CORE]].sum(0) if s == 'other' else y[idx[s]]
        v = resample(v, cfg.sample_rate, sr) if sr != cfg.sample_rate else v
        res[s] = v[..., :n]
    return res


def run(body, sr, n, plan, scale, model, device, progress=None):
    """One job: every stem in plan (all 'deformer') from one DeFormer pass, in the usual result format."""
    import time
    import torch
    from sep_core import decode_upload, encode_result
    t0 = time.time()
    mix = torch.from_numpy(decode_upload(body, n, scale)).to(device)
    print(f'input: {n} frames at {sr} Hz on {device}, plan {plan}')
    out = stems(mix, sr, list(plan), model, device, progress)
    gpu = str(device).startswith('cuda')
    return encode_result({s: out[s].float().cpu().numpy() for s in plan}, sr,
                         {'provider': 'CUDAExecutionProvider' if gpu else 'CPU', 'version': 3,
                          'secs': round(time.time() - t0, 2)}, models=plan)
