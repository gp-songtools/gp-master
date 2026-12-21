---
saved-at: 2026-12-21T20:22:21Z
saved-at-sha: f2b40dc
saved-at-branch: main
saved-from-cwd: /home/user/gp-master
---

DeFormer M is released and working: v72 added it as a per-stem model on Separate on: My server (vocals, drums, bass, Other); v73 shares full songs between up to four A100s (about 80 s for a 3-minute song instead of 4 minutes, same stems). The owner's first real song on v73 gave remarkable results. Nothing is in progress.

- Read `CLAUDE.md` (the `server/` entry covers `deformer_core.py`, `DFM_PARTS`, `part()`, batching and the out-of-memory fallback) and `server/README.md` before touching the server.
- Owner's listening verdict: DeFormer is best on dense, produced songs (especially vocals); on acoustic band songs with banjo, RoFormer/Demucs bleed slightly less. Keep it a per-stem choice; do not make it the default.
- The test harness lives only on branch `claude/fervent-darwin-g20zre` (`deformer-test/e2e.py` checks the shared run matches a one-GPU run; `.github/workflows/deformer-test.yml` runs on Modal when `deformer-test/RUN` changes). Never merge `deformer-test/` into main.
- The repo is public: never commit the owner's song links or audio, or put them in logs or unencrypted artifacts. The Modal token exists only as GitHub secrets; server changes deploy through `modal-deploy.yml` on pushes to main.
- Modal credits: monthly $30, period Dec 1–31; about $24 was left before v73 testing. A100 runs cost several times an L4; ask before long test runs.
- Owner's open to-dos: delete the `DEFORMER_SONGS` repo secret (no longer used). Possible next ideas, not agreed: DeFormer's extra stems (guitars, keys, strings) as separate stems in the page; DeFormer S as a faster option. Ask before starting either.
