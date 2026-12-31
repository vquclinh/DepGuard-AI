#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
bash scripts/smoke.sh --record
ffmpeg -loglevel error -y -i docs/media/demo.mp4 -vf \
  "setpts=0.68*PTS,fps=6,scale=920:-2:flags=lanczos,split[a][b];[a]palettegen=max_colors=144:stats_mode=full[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle" \
  -loop 0 docs/media/walkthrough.gif
