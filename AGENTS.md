# Working on RowVision

Instructions for anyone working on this repo, and for their coding agents (Claude Code, Codex and others). Read this before you change anything. Background on the product is in [README.md](README.md), [PRODUCT.md](PRODUCT.md) and [DESIGN.md](DESIGN.md). Current state and plans are in [docs/handover.md](docs/handover.md) and [docs/desktop-plan.md](docs/desktop-plan.md).

RowVision measures rowing technique from phone footage. The guiding rule: say "not scored" or "film closer" rather than show a number we cannot defend.

## The repo is public

The repo is public under GPL-3.0-or-later. Everything pushed can be seen and cached, even after it is deleted.

- **Never commit footage, frames, overlays, keypoint data or labels.** They show identifiable rowers, many of them juniors. `.gitignore` and the "No footage in repository" CI job catch most of it, but check anyway.
- `private/`, `videos/` and `.env` stay local. Nothing personal goes in git: no emails, phone numbers or notes about people.
- **Stage files by name** (`git add path/to/file`). Never `git add -A` or `git add .` on a folder: the working tree often holds untracked files that are not part of the work. Run `git status --short` before every commit and ask about any untracked file you did not create.
- Read your diff for anything personal before you push.

## Git and pull requests

- One branch per piece of work, off `main`. Keep `main` stable.
- Small commits, plain messages that say what changed.
- **No AI attribution anywhere on the repo:** no `Co-Authored-By` lines for agents, no "Generated with ..." footers in commits or pull request bodies. Commits go under your own git identity.
- Work from GitHub issues. Reference the issue in the pull request.
- **Post findings on the issue as you go**: numbers, causes, dead ends, rejected approaches and what is still open. If no issue fits, open one. Findings that live only in chat are lost.
- Open a pull request when the work is ready, and merge it yourself once its checks pass.
- **Anything that costs money needs a yes first.** Before merging, running or setting up anything that costs money (paid services, paid runners, extra storage, Actions use beyond the free minutes), stop and ask the person you work for. Tell them plainly that it will cost money and roughly how much, and go ahead only once they approve.
- Releases and deploys (Cloudflare Pages, R2 uploads, `latest.json`) are done by the owner only.

## Saving GitHub Actions minutes

CI runs on pull requests only, never again on `main` after a merge, and each job runs only when its files change. Keep it that way.

- **Check locally first**, so CI runs once and passes. Python runs in Docker; the host needs Docker and Node 26 (see `.nvmrc`).

  ```bash
  # Engine (services/vision)
  docker build -t rowvision-vision:dev services/vision
  docker run --rm -v "$PWD/services/vision:/app" -w /app rowvision-vision:dev \
    sh -c 'ruff check . && mypy rowvision && pytest --cov=rowvision --cov-fail-under=90'

  # Web app (apps/web)
  cd apps/web && npm ci && npm run lint && npm test && npm run typecheck && npm run build

  # Desktop app (apps/desktop)
  cd apps/desktop && npm ci && npm run build && npm test
  ```

  The worker, preview page and database are covered in [docs/runbook.md](docs/runbook.md); `.github/workflows/ci.yml` lists the exact steps of every job.
- **Batch related work into one pull request** instead of many small stacked ones. Each push re-runs every affected job.
- **Don't push every small fix separately** while a pull request is open; push when a batch of changes is ready.
- **Cancel runs that are no longer needed** (`gh run cancel <id>`).
- **Windows runs are manual only** (`workflow_dispatch`) and cost double. Don't start them unless the change needs a Windows check.
- **Watch for the Installers workflow.** Any pull request touching `apps/desktop/scripts/**`, `apps/desktop/electron-builder.yml` or `.github/workflows/installers.yml` starts the heavy installer build. Keep such changes out of ordinary pull requests, or cancel that run straight after pushing.
- `pip install -e` inside Docker leaves `*.egg-info` folders behind. They are ignored; don't commit them.

## How decisions are made

- **Design questions go to the owner; routine work does not.** Work on your own through implementation, tests and git steps. Bring the owner product and design questions only.
- **UI is picked from mock-ups before it is built.** For any new or changed screen, make several drawn mock-ups with different looks (placeholders, never real footage) and let the owner pick and refine over rounds. Don't build a screen until its look is signed off.
- Base colours are shades of green with white and black. Athletes can choose their own colours, so keep text readable for any choice. Use no club crest or name.
- On the website (`apps/site`), use few words: show the thing with one short line. No FAQ, status or caveat pages. Keep within the "black water" look in DESIGN.md, and keep scroll motion smooth.
- **Accuracy over speed.** A slower model is fine if hand labels show it is better. Prove it against hand labels first, on the same frames for every model.

## Measuring and scoring rules

These were decided by the owner. Don't change them without asking.

- Targets live in data files with their sources, never in code. One general standard; athletes and coaches can adjust ranges in Settings.
- Angle target ranges are **5° wide at most**. The one exception is finish layback, at -30 to -20.
- **Knee angles are never scored** by default, only shown as a rough guide. An overall score needs both catch and finish scored. Body angles lose all points 10° outside the target.
- Knee and elbow come from the **near leg and near arm only**, picked from the direction the rower faces. Trunk lean uses both shoulders and both hips.
- When rowers are too small to measure, say "film closer" and give no scores. Don't fall back to a slower model automatically.
- If the camera crosses to the other side of the boat: show a warning, use every stroke for timing, and take body angles from the rower's oar side only if most of their video is from it (otherwise show them unscored). Never average angles across both sides.
- Blades are only measured on the camera's side of the boat. Blade height is parked.
- Catch timing is judged against the rower you follow: stroke side follows stroke, bow side follows the seat behind stroke, scullers follow stroke.
- Stroke side is port (oar on the rower's right); bow side is starboard (oar on the rower's left). Sweep rigs are given seat by seat; never assume sides alternate. "Whole crew" mode asks only the boat and rig, with no "you".
- Don't invent per-side body-angle targets; the studies don't give them.

## Testing tips

- Test tracking, grouping or seat changes on detections from the app's re-encoded `working.mp4`, not the original video: decoding differences change which tracks form.
- After engine changes (`services/`), delete `apps/desktop/engine/` before building the installer, or it silently reuses the old engine. Check the installed engine's `--version` afterwards.
- Window tests (Electron, browsers) must not steal focus from whoever is using the computer. Never let a test open the user's real browser (stub `shell.openExternal`).
- Test the web app against the built image (`docker compose build web && docker compose up -d --no-deps web`, port 3100), not the dev server, before saying it works.
