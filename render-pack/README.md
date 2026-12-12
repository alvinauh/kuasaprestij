# Arkib Masa render pack (RTX 5070, local ComfyUI)

Renders the Sejarah Quest World art on your own GPU. No per-image fees. Plan context: `../docs/SEJARAH_QUEST_WORLD_PLAN.md` §10.
**Status: written but not yet run against a live ComfyUI** (this server has no GPU). Expect to tweak the workflow once.

## Files
| File | What |
|---|---|
| `assets.json` | 65 assets, one locked `style`, per-asset prompt/size/variants. `status`: `ready`, `needs-theme` (enemy theme comes from logged misconceptions), `needs-book` (relics are real items named in the Form 5 textbook) |
| `workflow_flux_api.json` | ComfyUI API-format workflow (FLUX.1 single-file checkpoint) |
| `render.py` | Sends assets to ComfyUI, resumable, fixed seeds |
| `sheet.py` | Contact sheet `out/sheet.html` for review |
| `upload.py` | Uploads `final/*.png` to Supabase Storage |

## One-time setup (your PC)
1. Install ComfyUI (the portable build with CUDA 12.8+ is needed for RTX 50-series). Start it: `python main.py` (serves :8188).
2. Put `flux1-dev-fp8.safetensors` (single-file checkpoint) in `ComfyUI/models/checkpoints/`. The 5070's 12 GB handles fp8 at 1024px (~20-40 s/image).
   Licence: FLUX.1 [dev] has a non-commercial licence for the *model*; check its terms for outputs before selling. The safe fallback is **FLUX.1 [schnell]** (Apache-2.0): change `ckpt_name` and use `--steps 4`.
3. `pip install requests`, copy this folder to the PC.

## Process
1. **Pilot:** `python render.py --pilot` (8 assets, 30 images, ~15 min). `python sheet.py`, open `out/sheet.html`.
   Judge on **consistency** of the Archivist across expressions, and on whether enemies/gear look like one world. Not on one pretty image.
2. **Fix the style before scaling.** Edit `style.positive` in `assets.json` (changing it later forces a full re-render). If the Archivist drifts between expressions, add a character LoRA or switch the expressions to image-to-image (ComfyUI `LoadImage` + `VAEEncode` at denoise ~0.5 from the neutral portrait).
3. **Batch:** `python render.py --status ready`. It skips finished files, so you can stop and resume.
4. **Review (required, from the plan):** a human checks every image for anachronisms and cultural accuracy, and the tone guardrail (no gore, weapons, real people, flags, or religious symbols).
5. **Pick winners:** copy the chosen file to `final/<asset_id>.png` (file name = asset id).
6. **Upload:** `SUPABASE_URL=... SUPABASE_SERVICE_KEY=... python upload.py`. The frontend reads `<public base>/<asset_id>.png`.
7. **After the Form 5 book is ingested:** fill the `needs-book` relic prompts and the `needs-theme` enemy themes from retrieved text, set their `status` to `ready`, then `--status ready` renders only the new ones.

## Notes
- FLUX at cfg 1.0 ignores the negative prompt, so the style `positive` text carries the "no text/no gore" rules. Labels and dates are drawn by the UI, never in the image.
- The "Kilauan" (dimmed) variant: try a CSS `grayscale/brightness` filter first; only render separate images if that looks poor. That is why the manifest has 65 assets rather than the plan's ~80.
- Resolution is the generation size; downscale for the app (WebP) before upload if bandwidth matters.
