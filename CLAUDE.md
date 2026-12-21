- **Directory map**
  - `index.html` — the whole app: CSS, markup and one inline `<script>` (DSP, players, UI)
  - `help.html`, `changelog.html`, `README.md` — user docs; keep in step with every user-facing change
  - `sep-pool.js`, `sep-worker.js`, `eta.js` — stem separation worker pool, ONNX inference worker, progress/ETA
  - `songspec.js`, `songdrive.js` — byte-identical copies of `gp-songtools/toolsmenu` `songspec/songspec.js` and `songdrive.js` (shared song spec, Google Drive); never edit here, copy again (`node toolsmenu/songspec/check-copies.js`)
  - `sep-remote.js` — optional separation on the owner's server (`separateRemote`, same result shape as `separateParallel`)
  - `server/` — that server: `sep_core.py` (NumPy port of `sep-worker.js`; on Modal the STFT runs on the GPU via CuPy, `xp=cupy`, falling back to NumPy), `demucs_core.py` + `roformer_core.py` (optional Demucs htdemucs_ft and BS-RoFormer vocals, run by `torch_core.py` in the PyTorch image, class `TorchSeparator`; RoFormer code fetched from ZFTurbo at pinned `ZF_COMMIT`, weights checked against `CKPT_SHA256`); `deformer_core.py` (optional DeFormer M, Meta, CC-BY-NC 4.0: own image with torch 2.7 because DeFormer needs >=2.6, class `DeFormerSeparator` on an A100; package pinned at `COMMIT`, weights checked against `CKPT_SHA256`; `grouped()` decodes the 12 slots in groups below 32 GB (all 12 at once on an A100); `accumulate()` runs `model.batch` windows per pass (2 on 80 GB, 1 below, one fewer on out-of-memory); songs over ~1 min are shared between up to `DFM_PARTS`=4 GPUs, one per 45 s (`parts_for`): `run` spawns `DeFormerSeparator.part` on contiguous shares of the window grid and adds their Hann-weighted sums, so the stems match a one-GPU run (checked by `deformer-test/e2e.py` on the work branch), a failed helper's share is redone locally; Other = the 9 non-core slots summed; one pass serves every DeFormer stem; `GROUPS` = optional stems made of several slots and left out of Other when asked for, so far `guitars`); per-stem plan via `/jobs?models=vocals:roformer,drums:demucs` (`model=` kept for older servers); `start` splits Standard stems (ONNX `Separator`), Demucs/RoFormer (`TorchSeparator`) and DeFormer (`DeFormerSeparator`) into parallel calls, `poll` merges them (`merge_results`); each result stem carries `model` and the page refuses a mismatch, which is how an old server shows up; offers per stem in `SEP_MODELS` (sep-remote.js) and `offers` (modal_app.py), keep both in step; Other: `mdx` = mix minus stems made in the page, `demucs`/`deformer` = server stem (`SEP_SRV_OTHER` in sep-remote.js; unticked stems are fetched with the same model and folded into it; `orig.stems.om` is `'demucs'` or `'deformer'` and saved stems then include `other`, flagged `S.om`; `orig.stems.raw` = that model's Other as separated, `leftApply()` sets `d.other = raw + leftAmt% x (song - all four)`; `guitars` = optional fifth stem, only with DeFormer Other (`gtrWant`/`gtrOn`/`stemOpts`, tick `ss-guitars`), `/check` is asked before uploading, `analyzeStems` judges it together with other; `leftAmt` is in `snap()`, `lpSig()` and the song record as `lo`; saving stores `raw`); `api.py` (token, CORS, jobs, `/check` lists `models`), `modal_app.py` (Modal deploy: Standard on a T4, Demucs/RoFormer on an L4, DeFormer on an A100), `local.py` (self-hosted), `kit/` (setup.ps1, setup.sh, README.txt for the user kit that `sepKitZip` in `sep-remote.js` zips in the browser from `SEP_KIT`; keep that list in step with the files); models come from a local `models/` folder or are fetched from the site at image build, both checked against `MODEL_SHA256` in `modal_app.py`; setup in `server/README.md`; `.github/workflows/modal-deploy.yml` redeploys it to Modal on pushes to `main` that touch `server/` or `models/` (repo secrets `MODAL_TOKEN_ID`/`MODAL_TOKEN_SECRET`); check its run in the Actions tab after pushing server changes
  - `models/*.onnx` (~123 MB), `ort/` — MDX-Net models and vendored onnxruntime-web 1.20.1 (unmodified)
  - `docs/stem-separation.md` — verified per-model separation parameters
  - `design-system/gp-mastering/` — `MASTER.md` (tokens, type, components) + `pages/plan.md` (layout plan); all three pages share its tokens; read before UI changes
- **Commands** (no build step, no package manager, no test suite)
  - Serve (separation fails on `file://`): `python3 -m http.server 8765 >/dev/null 2>&1 &`
  - Syntax-check workers: `node --check sep-pool.js && node --check sep-worker.js && node --check eta.js`
  - Syntax-check inline script: `node -e "const s=require('fs').readFileSync('index.html','utf8');new Function(s.match(/<script>([\s\S]*?)<\/script>/)[1])"`
  - Smoke test (needs server; silent unless page errors): `node -e "require('playwright').chromium.launch().then(async b=>{const p=await b.newPage(),e=[];p.on('pageerror',x=>e.push(x.message));await p.goto('http://localhost:8765/index.html');await b.close();if(e.length){console.error(e.join('\n'));process.exit(1)}})"`
  - Test WAV (40 s, stereo): `python3 -c "import numpy as n,wave;f=44100;t=n.arange(f*40)/f;x=.2*n.sin(2*n.pi*80*t)+.1*n.sin(2*n.pi*1e3*t)+.05*n.random.randn(t.size);y=(n.clip(n.stack([x,.9*x],1),-1,1)*32767).astype('<i2');w=wave.open('/tmp/gpm-test.wav','wb');w.setnchannels(2);w.setsampwidth(2);w.setframerate(f);w.writeframes(y.tobytes())"`
  - Load a file in Playwright: `page.setInputFiles('#file', path)`, then wait for `#pv` to be enabled
  - MP3/M4A encoders load from CDNs; if blocked, test with WAV output
- **Release checklist for user-facing changes**
  - Bump `<small>vNN</small>` in the `index.html` `<h1>`
  - `changelog.html`: new `<h2 id="vNN">` entry at top, move `<span class=cur>Latest</span>` to it, update the `#vNN` jump link
  - `CHANGELOG.md` mirrors `changelog.html` (same versions and items, Added/Changed/Fixed); update both
  - Update the matching `help.html` section and the `HELP` object in `index.html` (keys match `.lbl` text prefixes)
  - Update `README.md` if a feature is added or renamed
  - Check layout at 375 px and 1440 px wide; `document.documentElement.scrollWidth` must equal viewport width
- **Code style**
  - Match the existing dense style: short names, one-line functions, `$=id=>document.getElementById(id)`
  - No frameworks, no build tooling, no new CDN dependencies; pin exact versions if unavoidable
  - Colors only via CSS vars on `:root` with the dark-mode overrides already defined
- **Processing chain** (`pipeline()` in `index.html`)
  - Order: region gain → region EQ (`regEq`) → noise reduction → `fullMaster()` / `render()` (polish) / none → region skip/tame → Tone EQ (`eqRender`) → `finish()` (loudness match + true-peak `limit()`)
  - Tone EQ must stay before `finish()` so target LUFS and ceiling hold
  - Region effects (`FXM`/`FXP`, `fxFix`): filter/pan in place (`fxFilter`, `fxPan`); reverb/delay are sends rendered from the whole-song or whole-stem source from `r.s` and cached (`fxWet`, key includes source id and BPM) so any buffer offset gets its tail; `regFx` applies both at the mix stage and in `stemRegions`
  - Pitch shifting: `pvShift(x,rat,frz)` = phase-locked vocoder stretch + resample on one time map (no bin moving); `pvRegion` pads by `PVPAD`; used by the `pitch` region effect (`fxPitch`, cached) and the pitch riser
  - Generated sounds (`GENM`: riser, down) rendered by `genRender`, cached in `fxCache`, added by `regGen` after noise reduction; level relative to `songRms()`; tape riser reads the mix or a stem (`genSrc`, `genWait`)
  - Arrangement: `orig` = decoded file + stems in file coords; `arr` = null or `[[a,b],...]` source sample ranges; `arrRebuild` makes working `src`/`stemData` (`arrCat`, 20 ms crossfades); `arrApply` carries regions, grid phase and pending AI edits through a change (`outToSrc`/`srcToOut`); separation and saved stems always use `orig`; caches keyed with `arrGen`
  - Beat grid `grid={bpm,t0,src,secs?}` (`detectGrid`, `snapT`); saved per song, part of `snap()` undo and `lpSig()`
  - Tempo map: `secs` = markers `[{t,bpm}]`; read the grid only through `gSecs`/`secAt`/`bpmAt`/`barNoAt`/`barAt`/`gridBeats`/`snapT`; `gFind` proposes markers, `gRefine` least-squares fits each section and merges markers that are not real slips (onsets from cached `gOnsets`)
  - Beat mode (`beatMode()`): `grid.bt` = tracked beat times (`trackBeats`, DP beat tracker), `grid.b0` = bar-1 beat index, `secs` = bar restarts; `bbOf()` memoises beat-in-bar/bar numbers; every grid helper branches on it
  - Stem edits (`isStemEdit`: region with `r.stem` and a `TARG` mode) run per stem in `buildFromStems` via `stemRegions`; mix-level `regEnv`/`regEq` skip them; `stemWait()` explains why one is not applied
  - `pipeline(...,{raw:true,G})` returns pre-EQ base for preview chunks; `G` = whole-song `analyze()`/RMS/`distSample` measured once
  - `say()`/`tick()` are muted/fast while `sayMute` is set (background renders)
- **Listen player (rolling mastered preview)**
  - State in `lp` (cache, per-settings gain `lp.g`, mode) and `wp` (scheduled segments, two buses `og`/`mg`)
  - Chunks: `SEG`=5 s on a fixed grid from the play-range start, `PRE`=2 s pre-roll, `XF` crossfade; cache key = `lpSig()` hash + grid span
  - Any new setting that changes the sound must be in `getCfg()`; `lpSig()` and undo `snap()` read it
  - "Apply to preview" buttons are attached to card titles (`h2.lbl`: Stem balance, Reference tracks, Sound, Master) by the IIFE at the end of the script; a new settings card that the preview renders goes in its `keys` list
- **Settings, undo, storage**
  - Persist via `getCfg()`/`applyCfg()` (validate every field in `applyCfg`); `DEFCFG` is captured before `cfgLoad()`
  - localStorage keys: `gpmaster.cfg.v1`, `gpmaster.refs.v1`, `gpmaster.setups.v1`, `gpmaster.workers.v1`, `gpmaster.sepsrv.v1` (Separate on, server URL, per-stem `models`, stem `ticks`; token only when Remember is ticked), `gpmaster.ai.v1`, `gpmaster.aikey.v1` (only when Remember is ticked), `gpmaster.ui.v1` (snap), `gpmaster.drive.v1` (Save to Google Drive too, `1`/`0`; not a sound setting, kept out of `getCfg`/`lpSig`); never change a key's format without migration
  - Undo history (`H`) records on any document click/change/pointerup/keyup; non-user changes call `histAbsorb()`
  - IndexedDB `gpmaster` (stores `stems`, `songs`) keyed by SHA-256 of file bytes (`songFp`): 16-bit stems without `other` (unless it came from Demucs or DeFormer, `S.om`), plus regions/stem levels (`songSaveSoon`, `songRestore`); keep 5 songs' stems
- **Song spec and Google Drive**
  - Song spec (format: toolsmenu `songspec/SPEC.md`): GP Mastering only reads `title`, `bpm`, `key` (shown in "From the song spec", never used for the beat grid) and writes no sections; the app works unchanged if `songspec.js` or `songdrive.js` fail to load (`SS`/`SD` null)
  - Masters go to the song's Drive `audio/` folder (`driveMaster`): `SongDrive.signIn()` straight from the click before any await; never overwrite (name gets ` (2)`); `drive_folder` written only while empty (`by: 'gp-master'`); title via prompt when the spec has none; the last master is kept in memory only (`lastMaster`)
- **Tone EQ**
  - Bands defined once in `EQB` (9 octave bands, ±`EQR` dB); markup ids `eq-<k>`, `eqv-<k>`, `eqt-<k>`
  - Same Web Audio biquads run live (`eqNodes`) and offline (`eqRender`); A/B master plays only `eqDelta()` over the baked EQ
  - Old saved keys (`lo`,`lm`,`mid`,`hm`,`hi`) are migrated in `applyCfg`; keep that mapping
- **AI suggestions (Gemini)**
  - Browser calls `generativelanguage.googleapis.com/v1beta` with header `x-goog-api-key`; never put the key in a URL, log or error text
  - Model answers must match `AISCHEMA` (actions: level, eq, tame, bypass, filter, reverb, delay, pan, riser, downlifter, pitch_shift, repeat, cut); `aiParse` validates and clamps; target/source `guitars` without a Guitars stem falls back to Other (`aiToOther`), level cuts are blocked (`aiBlock`); Gemini is offered `guitars` only when the stem exists; paste import uses the same parser
  - Escape all model text with `esc()` before inserting HTML
  - Accepted edits become regions with `note`; test with Playwright `page.route('https://generativelanguage.googleapis.com/**')` mocks
- **Layout**
  - `.cols` > `.colL` (sticky: file, Listen, Arrangement, Volume automation, AI suggestions) + `.colR` (stems, settings, results); two columns at ≥1080 px, `display:contents` below
  - At ≥1080 px `lisPlace()` moves `#lisCard` before `.cols` (full-width strip, taller `#wav`); below, back into `.colL` before `#arrCard`
  - Mini player `#mini` shows when `.wprow` scrolls above the viewport (`miniCheck`)
  - Metronome: `wpClicks` schedules beat clicks per player segment into `wp.ck` (`clickOn`, saved in `gpmaster.ui.v1`)
- **Stem separation**
  - Per-model `n_fft` is not inferable from the ONNX shape; wrong values fail silently. Change only with `docs/stem-separation.md`
  - Do not edit or re-commit `models/` or `ort/` files; they are large vendored binaries
  - Server separation (`server/sep_core.py`) must match `sep-worker.js`: same `MODELS`, chunking and STFT; change both together
  - Server wire format (documented in `server/modal_app.py`): upload int16 interleaved + `scale`; result = uint32 header length, JSON header, one 16-bit FLAC per stem; token only in `Authorization: Bearer`, never in a URL, log or error text
  - Test server mode locally: `GPM_TOKEN=t python3 server/local.py 8790` (needs `onnxruntime numpy soundfile fastapi[standard]`), then Separate on: My server with `http://localhost:8790`
  - Used by another app: Randomash (`gp-songtools/gp-randomash`, `split.html`) loads this site's `sep-pool.js`, `sep-worker.js`, `eta.js`, `ort/` and `models/` from `../gp-master/` and runs them unmodified; keep those paths and the `sep-pool.js` interface stable, or update Randomash in step
- **Analytics, privacy, credits**
  - `index.html`, `help.html`, `changelog.html` end with the Cloudflare Web Analytics snippet (same token on all GP Song Tools); `stems.html` is an instant redirect and has none
  - Suite Privacy & credits page: `https://gp-songtools.github.io/toolsmenu/privacy.html` (repo `gp-songtools/toolsmenu`); update it and `help.html#credits` when changing what is sent, stored or credited
- **Publishing (GitHub Pages, branch `main`)**
  - Each publish copies the whole site, about 132 MB (almost all `models/` and `ort/`); normally ~40 s
  - If a "pages build and deployment" run times out in `syncing_files` (first seen 2026-11-09, a GitHub-side problem), its re-runs can stick in "queued" and can't be cancelled; a new commit on `main` starts a fresh publish instead
  - Option on file: move `models/` to a separate org site (e.g. `gp-songtools/gp-models`) so this site's publishes are ~1 MB; not done, ask the owner first (Randomash's `split.html` would need the new model paths too)
- **Git**
  - Pushing directly to `main` is allowed (owner's instruction); fetch first and push only as a fast-forward
  - Branch + PR to `main` is still fine when the owner asks for one
  - Run the syntax checks and smoke test before every push

# Multi-Agent Delegation Rules
When acting as the primary session (Opus), operate as a **Tech Lead and Architect**. Conserve primary context and rate limits by delegating execution work to specialized subagents whenever possible.
## Available Subagents
1. **`haiku-helper` (Fast Scout & Clerk)**
- **When to delegate:** File discovery, searching across the codebase (`Grep`/`Glob`), checking git status or commit logs, reading configuration files, and summarizing documentation.
- **Constraint:** Read-only tasks. Do not ask `haiku-helper` to write or edit code.
2. **`sonnet-worker` (Builder & Tester)**
- **When to delegate:** Implementing features from a finalized specification, writing unit or integration tests, refactoring isolated modules, fixing localized bugs, and running test/build suites.
- **Constraint:** Always provide clear requirements, target file paths, and expected behavior when invoking `sonnet-worker`.
## Orchestration Workflow
1. **Explore First:** Before planning changes, dispatch `haiku-helper` to locate relevant files and summarize existing patterns.
2. **Design & Plan:** Synthesize the findings in the main session and outline the architectural plan or edge cases.
3. **Delegate Implementation:** Hand off well-scoped coding, refactoring, and test-writing tasks to `sonnet-worker`. You may launch multiple `sonnet-worker` instances in parallel for independent modules.
4. **Review & Verify:** Inspect the changes made by `sonnet-worker` (or have `haiku-helper` summarize `git diff`) to ensure architectural alignment before concluding the task.
