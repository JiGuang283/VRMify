<p align="center">
  <img src="ui/web/icon.png" width="72" alt="">
</p>

<h1 align="center">VRMify</h1>

<p align="center">
  Turn MMD / PMX models — and FBX, unitypackage, Unreal and XNALara models — into VRM avatars.<br>
  Drop in a file or a whole archive, preview the result, done. No Blender, no Unity, no plugins.
</p>

<p align="center">
  <a href="https://github.com/JiGuang283/VRMify/releases/latest"><img src="https://img.shields.io/github/v/release/JiGuang283/VRMify?label=download" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-0078d4" alt="Windows / macOS / Linux">
  <img src="https://img.shields.io/badge/VRM-1.0%20%7C%200.x-7b61ff" alt="VRM 1.0 / 0.x">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-007ec6" alt="License: GPL-3.0"></a>
</p>

<p align="center">
  English | <a href="README_SC.md">简体中文</a>
</p>

<p align="center">
  <img src="docs/images/en/overview.webp" width="900" alt="VRMify: files and settings on the left, the 3D preview and the Tune panel on the right">
</p>

## Highlights

- **One window, nothing to install.** Portable builds for Windows, macOS and Linux. The converter itself is plain Python, so there
  is no Blender, Unity or add-on chain to set up.
- **Looks right out of the box.** MToon toon shading built from the PMX toon textures, transparency decided per
  texture, A-pose raised to T-pose, and VRoid-style emotion presets that move brows, eyes and mouth together.
- **Physics that moves like a native VRM.** PMX rigid bodies become VRM 1.0 SpringBone chains and colliders with
  dedicated policies for hair, skirts, ribbons, tails/capes, sleeves and accessories, plus stability guardrails against
  rest sag and jitter. Models without physics get chains from their bone names.
- **A clean skeleton.** MMD, VRChat, Mixamo and Unity bone names map to the VRM humanoid; append (付与) bones, IK,
  tip and control bones that do nothing in VRM are merged or removed, leaving a VRoid-like hierarchy.
- **Feed it what model sites hand out.** Drop a zip, 7z or rar as is: models are found inside, props and
  outfit-only models are skipped, and garbled Japanese / Chinese file names in old zip files are restored.
- **See it before you use it.** A three-vrm preview (the same rules as UniVRM) with walk / run motions, expressions,
  and skeleton and collider overlays. Fix presets, physics, the gaze range or the thumbnail without converting again.
- **Valid output.** Output passes the official VRM JSON Schema and avoids the data that makes UniVRM imports
  fail.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/en/preview.webp" alt="Preview with motions and lighting"></td>
    <td width="50%"><img src="docs/images/en/skeleton.webp" alt="Skeleton overlay, bones coloured by role"></td>
  </tr>
  <tr>
    <td><b>Preview</b>: idle, walk and run motions, lighting, expressions</td>
    <td><b>Skeleton overlay</b>: humanoid, weighted and physics bones; name and parent on hover</td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="docs/images/en/tune.webp" height="420" alt="Tune panel with a physics chain and its colliders shown">
      <img src="docs/images/en/batch.webp" height="420" alt="Conversion log">
    </td>
  </tr>
  <tr>
    <td colspan="2"><b>Tune</b>: presets, gaze and physics per chain, with the chain and its colliders shown ·
      <b>Log</b>: what was converted, merged or skipped</td>
  </tr>
</table>

<sub>Model in the screenshots: 奥黛塔 (provided by miHoYo, edited by 观海), shown under its terms of use.</sub>

## Quick start

1. Download the build for your platform from [Releases](https://github.com/JiGuang283/VRMify/releases/latest):
   - **Windows (x64)**: `VRMify-v<version>-win64.zip` — unzip and run `VRMify.exe`.
   - **macOS (Apple Silicon)**: `VRMify-v<version>-macos-arm64.zip` — unzip and open `VRMify.app`.
   - **Linux (x64)**: `VRMify-v<version>-linux-x64.tar.gz` — extract and run `./VRMify` (opens in your browser).
2. Drag model files, folders or archives into the window and click **Start conversion**.
3. Click the eye icon next to a file to preview the VRM; adjust it in **Tune** if needed.

> [!NOTE]
> - **Windows**: the exe isn't code-signed, so SmartScreen may show "Windows protected your PC" the first time — click **More info → Run anyway**. The window uses the system WebView2 (built into Windows 11 and almost every Windows 10); without it the UI opens in your browser, says why at the top, and still takes dropped or added files (they are copied first).
> - **macOS**: the app isn't notarized with an Apple developer certificate; if Gatekeeper says it is damaged or can't be verified, run `xattr -cr VRMify.app` in Terminal (or allow it under **System Settings → Privacy & Security → Open Anyway**). Settings and default exports are stored in `~/Library/Application Support/VRMify`.
> - **Linux**: runs in browser mode by default (no GTK / WebKit2GTK dependency required); dropped or added files work the same way.
> - The interface and conversion log are in English or Chinese (switch at the top right); the first start follows the system language.

## Supported formats

| Input | |
|---|---|
| **PMX** (MMD) | the main path: skeleton, materials, morphs and physics are all converted |
| **FBX**, **unitypackage** | Unity / VRChat-style models; facing and texture alpha are detected |
| **uemodel** (UEFormat), **psk / pskx** (Unreal ActorX) | Unreal models; uemodel parts can be aligned to a full-body reference |
| **xps** (XNALara) | |
| **zip / 7z / rar** | lists models inside so you can preview any one on demand, or converts them all; supports entering a password for encrypted archives (7z / rar / AES zip use 7-Zip, WinRAR, Bandizip or `unrar`; unencrypted 7z / rar also work with built-in `tar` on Windows & macOS) |
| **VRM** | opens in the preview and the Tune panel |

Output: **VRM 1.0** or **VRM 0.x** (both with SpringBone physics), or **PMX** only (in *PMX only* mode, the preview shows the raw PMX as-is with its original facing, textures, skeleton/IK bones and vertex morphs).

## What the conversion does

<details>
<summary><b>Skeleton</b></summary>

- MMD standard bone names (and common English, VRChat, Mixamo and Unity names) map to the VRM humanoid; missing
  required bones get placeholders so the hierarchy stays valid.
- Append (付与) bones such as 足D are merged into the bones they follow, together with their weights (preserving
  humanoid slots such as eye-limit rigs); helper bones that follow a joint partly (knee or elbow helpers) share their
  weights with the joint.
- The log warns when part of the mesh would not follow the joint it follows in MMD, or when a humanoid bone sits
  clearly in the wrong place.
- Bones that move nothing in VRM — IK, tip bones, operation centres — are removed. With "Remove control bones"
  (on by default) unweighted intermediate bones such as センター or グルーブ go too, so the hierarchy is
  Root > Hips. Skinning and motion are unchanged.
- Posed into the T-pose VRM expects: A-pose arms raised, palms down, fingers straight, thumbs 45° forward;
  hips are moved to the pelvis.
</details>

<details>
<summary><b>Materials</b></summary>

- MToon shading: shadow colour and the light/shadow boundary come from the PMX toon textures.
- Opaque, cutout or transparent is decided from the textures themselves (ignoring global fade-all morphs); permanently
  invisible `alpha=0` helper materials are pruned automatically, and materials get unique names.
- Optional texture slimming (smaller size, JPEG for opaque textures) often halves the file.
</details>

<details>
<summary><b>Expressions</b></summary>

- Blink and the vowels (aa / ih / ou / ee / oh) map from MMD, VRoid, VRChat, ARKit and common Chinese names.
- Emotion presets (happy, angry, sad, relaxed, surprised) combine brow, eye and mouth morphs like VRoid.
- Material, bone and UV morphs are converted (pose-calibration bone morphs such as T-Pose/A-Pose are skipped); single-eye
  winks are matched by vertex displacement, and gaze expressions are added from the eye bones.
- `hideHighlight` (eye highlights off) and `tongue` are added under fixed names — from the model's own morphs, or
  generated from the eye highlight materials.
</details>

<details>
<summary><b>Physics</b></summary>

- PMX rigid bodies and joints become VRM 1.0 SpringBone chains, colliders and collider groups across seven calibrated
  categories (hair, bust, skirt, ribbon, tail/cape, arm sleeves and leg accessories).
- Built-in stability guardrails prevent rest sag on long tails/capes, short-segment jitter and collider bounce while
  keeping sleeve laces, back ribbons and shoelaces moving naturally; skirt chains get normal-shifted leg colliders so
  the skirt moves as one piece.
- Models without rigid bodies (FBX and others) get chains for hair, skirts, sleeves, ribbons and tails from their bone
  names.
</details>

Details and all options: [PMX → VRM](docs/pmx-to-vrm.md), [Other formats → PMX](docs/other-formats.md),
[Custom conversion rules](docs/rules.md) (in Chinese).

## Using the app

**Settings** sit in three tabs: **Convert** (target, characters only, physics, expressions, file size, where to
save, and conversion rules; more under *Advanced*), **Other formats** (FBX / uemodel / psk / xps options) and **Metadata** (author,
version and license written into every VRM; defaults to the most restrictive terms).

**Preview controls**

| | |
|---|---|
| Left drag / right drag / wheel | rotate / pan / zoom toward the pointer |
| Double-click the model | orbit around that point |
| `R` or `Home`, or double-click the background | back to the selected framing |
| **Bones** switch | skeleton overlay; hover a bone for its name and parent |

**Tune** changes a converted model without converting again: name and thumbnail, which morph each preset uses and
how strong, the gaze range, and physics stiffness and gravity overall or per chain. Hover a chain to see it with
the colliders it hits; pin it or point the camera at it. Changes are written into the VRM and reapplied the next
time the file converts.

A face thumbnail is captured automatically after each conversion (can be turned off; a thumbnail you set yourself
is kept).

## Command line

```bash
python convert/pmx2vrm.py "model.pmx" -o "model.vrm"     # VRM 1.0
python convert/pmx2vrm.py "model.pmx" --spec 0x          # VRM 0.x
python convert/pmx2vrm.py "model.pmx" --rules my.json    # with custom JSON rules (Conversion rules → Manage… or Alt+Shift+R)
python convert/fbx2pmx.py "model.fbx" -o "model.pmx"     # other formats → PMX, then VRM
python tools/qa/check_vrm.py "model.vrm"                 # validate a VRM (structure + official schema)
```

## FAQ

<details>
<summary><b>Unity or a game hangs while importing</b></summary>

Usually UniVRM hit invalid data. Check the file with `python tools/qa/check_vrm.py file.vrm`. A Unity app's log at
`%USERPROFILE%\AppData\LocalLow\<company>\<product>\Player.log` names the exception.
</details>

<details>
<summary><b>The model is white or some parts have no texture</b></summary>

Textures have to be next to the model, where the PMX expects them: add the whole model folder or the archive, not
just the .pmx. A texture that sits in another subfolder of the model folder is found by its name; the conversion log
lists any that are still missing or can't be read.
</details>

<details>
<summary><b>The face looks flat or has no shadows</b></summary>

Faces on native VRM models such as VRoid are mostly flat too; shading comes from cast shadows (hair and so on).
Shadow colour comes from the PMX toon textures. Check it with the preview's lighting angle and shadow switch.
</details>

<details>
<summary><b>Hair or skirts jitter or clip</b></summary>

SpringBone is an approximation of MMD physics. Adjust stiffness and gravity overall or per chain in Tune; hover a
chain to see which colliders it uses.
</details>

<details>
<summary><b>Holes, black edges or missing hair sheets</b></summary>

Turn on "All materials double-sided" under *Advanced* on the Convert tab. Outline shells (an inverted copy around the
face or body) and the inner sides of clothes stay single-sided, otherwise they would cover the model; the log lists
them. The conversion log also shows how the triangle winding was decided.
</details>

<details>
<summary><b>An FBX faces away or its transparency is wrong</b></summary>

Turn on "Extra 180° turn" or try another "Texture alpha" mode on the Other formats tab.
</details>

## Known limitations

- VRM 0.x physics is approximated from the 1.0 result: one set of parameters and one hit radius per chain, and
  sphere colliders only.
- PMX joints between neighbouring skirt chains have no SpringBone equivalent, so skirts move less as one piece than
  in MMD.
- Multiply sphere maps and the shared toon07–10 textures have no MToon equivalent; outlines are off by default.
- Expression presets are matched by name; unusual names need presets assigned in Tune.
- XPS models have no morphs.

## Running from source

Python 3.10 or newer.

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt   # optional: pywebview (own window), Pillow (faster textures)
python ui/app.py                                # or double-click VRMify.bat; --browser opens it in the browser
```

Without the optional packages conversion still works; the UI opens in the browser and texture slimming is
unavailable.

<details>
<summary><b>Project layout and development</b></summary>

```
convert/   converters: pmx2vrm.py (PMX → VRM) and its stages in vrmconv/, rules/ (built-in JSON rules engine),
           fbx2pmx / uemodel2pmx / psk2pmx / xps2pmx, pipeline.py (the app's conversion flow), vrm_edit.py (Tune)
formats/   file formats: pmxio, vrmio (GLB), fbx_reader, uemodelio, pskio, xpsio, archive
ui/        desktop app: app.py (entry), server.py (backend), web/ (pages), viewer/ (three-vrm preview)
tests/     unit tests on small generated models (synth.py)
tools/     batch conversion, VRM checks, physics tests, regression on real models, release build
docs/      conversion notes
```

```bash
pip install -r requirements-dev.txt           # jsonschema, pyinstaller, …
python -m unittest discover -s tests          # unit tests
python tools/regress.py record <model dir>    # record results on your own models (kept out of the repo)
python tools/regress.py check                 # re-convert and compare after a change
python tools/build_release.py                 # → dist/VRMify-v<version>-win64.zip
```

Releases: bump `ui/version.py`, commit, push a `v<version>` tag; GitHub Actions tests, builds, smoke-tests the exe
and drafts the release.
</details>

## Contributing

Bug reports and pull requests are welcome. When reporting a conversion problem, click **Copy** in the Log card or attach `vrmify.log` / `startup.log` and
describe the model (where it comes from, which format) — please don't attach model files you aren't allowed to
share. Run the unit tests before opening a pull request.

## License

- VRMify is licensed under [GPL-3.0](LICENSE). Based on [SaraKale/Model-To-PMX](https://github.com/SaraKale/Model-To-PMX).
- The preview uses [three.js](https://threejs.org/) and [three-vrm](https://github.com/pixiv/three-vrm) (MIT);
  see `ui/viewer/vendor/`.
- **Make sure you're allowed to use a model before converting it.** Many MMD models forbid redistribution or
  modification, and the converted VRM is bound by the same terms.
