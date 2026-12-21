"""End-to-end check of the server's DeFormer class on Modal (synthetic audio; no user data).
  modal run deformer-test/e2e.py
Builds every image of server/modal_app.py as a deploy would (as an ephemeral app, so the deployed
server is untouched), runs DeFormerSeparator on 20 s of stereo test signal and checks the result, then times 3 minutes
on one GPU and shared between GPUs and checks both give the same stems."""
import json, pathlib, struct, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / 'server'))
from modal_app import app, DeFormerSeparator  # noqa: E402


def song(secs):
    import numpy as np
    sr, n = 44100, int(44100 * secs)
    t = np.arange(n) / sr
    rng = np.random.default_rng(0)
    x = (.2 * np.sin(2 * np.pi * 110 * t) + .1 * np.sign(np.sin(2 * np.pi * 330 * t)) * np.exp(-4 * (t % .5))
         + .05 * rng.standard_normal(n))
    mix = np.stack([x, .9 * x]).astype(np.float32)
    scale = float(max(1.0, np.abs(mix).max()))
    body = np.round(mix.T / scale * 32767).astype('<i2').tobytes()
    return sr, n, mix, scale, body


def decode(out, sr, n):
    import io
    import numpy as np
    import soundfile as sf
    hl = struct.unpack('<I', out[:4])[0]
    head = json.loads(out[4:4 + hl])
    at, stems = 4 + hl, {}
    for s in head['stems']:
        y, fs = sf.read(io.BytesIO(out[at:at + s['bytes']]), dtype='float32', always_2d=True)
        at += s['bytes']
        stems[s['name']] = y.T * s['scale'] * 32768 / 32767
        assert fs == sr and y.shape[0] == n, (s['name'], fs, y.shape)
    return head, stems


PLAN = {'vocals': 'deformer', 'drums': 'deformer', 'bass': 'deformer', 'guitars': 'deformer', 'other': 'deformer'}


@app.local_entrypoint()
def main():
    import time
    import numpy as np
    sr, n, mix, scale, body = song(20)
    plan = PLAN
    head, stems = decode(DeFormerSeparator().run.remote(body, sr, n, plan, scale, 'e2e-check'), sr, n)
    names = [s['name'] for s in head['stems']]
    models = {s['name']: s.get('model') for s in head['stems']}
    total = sum(stems.values())
    recon = 10 * np.log10(np.sum(mix ** 2) / (np.sum((mix - total) ** 2) + 1e-12))
    print('stems', names, 'models', models, 'provider', head.get('provider'), 'secs', head.get('secs'))
    print('levels dB', {k: round(float(10 * np.log10(np.sum(v ** 2) / np.sum(mix ** 2) + 1e-12)), 1) for k, v in stems.items()})
    print(f'sum of stems vs mix: {recon:.1f} dB')
    assert sorted(names) == sorted(plan) and all(m == 'deformer' for m in models.values()), 'wrong stems or models'
    assert 'CUDA' in head.get('provider', ''), 'did not run on the GPU'
    assert recon > 10, 'stems do not add back up to the mix'
    print('E2E OK')

    sr, n, mix, scale, body = song(180)
    runs = {}
    for label, parts in (('1 GPU', 1), ('shared, cold', 4), ('shared, warm', 4)):
        t0 = time.time()
        h, st = decode(DeFormerSeparator().run.remote(body, sr, n, plan, scale, 'e2e-' + label, parts), sr, n)
        runs[label] = st
        print(f'3 min song, {label}: {time.time() - t0:.1f} s wall, {h.get("secs")} s on the server')
    for label in ('shared, cold', 'shared, warm'):
        for k in plan:
            a, b = runs['1 GPU'][k], runs[label][k]
            d = 10 * np.log10(np.sum((a - b) ** 2) / np.sum(mix ** 2) + 1e-20)  # vs the mix: a near-silent stem's own level is noise
            print(f'{label} vs 1 GPU, {k}: difference {d:.1f} dB below the mix, max {np.abs(a - b).max():.2e}')
            assert d < -40, f'{label} {k} differs from the unshared run'
    print('SPLIT OK')
