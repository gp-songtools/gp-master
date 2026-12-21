"""End-to-end check of the server's DeFormer class on Modal (synthetic audio; no user data).
  modal run deformer-test/e2e.py
Builds every image of server/modal_app.py as a deploy would (as an ephemeral app, so the deployed
server is untouched), runs DeFormerSeparator on 20 s of stereo test signal and checks the result."""
import json, pathlib, struct, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / 'server'))
from modal_app import app, DeFormerSeparator  # noqa: E402


@app.local_entrypoint()
def main():
    import io
    import numpy as np
    import soundfile as sf
    sr, n = 44100, 44100 * 20
    t = np.arange(n) / sr
    rng = np.random.default_rng(0)
    x = (.2 * np.sin(2 * np.pi * 110 * t) + .1 * np.sign(np.sin(2 * np.pi * 330 * t)) * np.exp(-4 * (t % .5))
         + .05 * rng.standard_normal(n))
    mix = np.stack([x, .9 * x]).astype(np.float32)
    scale = float(max(1.0, np.abs(mix).max()))
    body = np.round(mix.T / scale * 32767).astype('<i2').tobytes()
    plan = {'vocals': 'deformer', 'drums': 'deformer', 'bass': 'deformer', 'other': 'deformer'}
    out = DeFormerSeparator().run.remote(body, sr, n, plan, scale, 'e2e-check')
    hl = struct.unpack('<I', out[:4])[0]
    head = json.loads(out[4:4 + hl])
    at, stems = 4 + hl, {}
    for s in head['stems']:
        y, fs = sf.read(io.BytesIO(out[at:at + s['bytes']]), dtype='float32', always_2d=True)
        at += s['bytes']
        stems[s['name']] = y.T * s['scale'] * 32768 / 32767
        assert fs == sr and y.shape[0] == n, (s['name'], fs, y.shape)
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
