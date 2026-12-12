#!/usr/bin/env bash
# Cut a piece of N seconds (default 5) at every start time and merge the pieces,
# in the given order, into one video.
#
# Usage:
#   ./cropvideo.sh VIDEO TIME [TIME ...] [-d SEC] [-o DIR] [--separate] [--copy]
#
# TIME formats:
#   3.45      3 min 45 s        (seconds always two digits: 3.05, not 3.5)
#   1.02.03   1 h 2 min 3 s
#   45        45 s              (a number without a dot is seconds)
#   3:45 and 1:02:03 work too.
#
# Options:
#   -d, --duration SEC   length of each piece in seconds (default 5, fractions allowed: 2.5)
#   -o, --out DIR        output folder (default: the folder of the source video)
#   --separate           do not merge: one clip per time, NAME_cropped_03m45s.mp4, ...
#   --copy               no re-encoding: fast and lossless, but a piece starts at the
#                        keyframe before TIME, so it can begin a few seconds early
#   -h, --help           show this help
#
# Example:
#   ./cropvideo.sh ~/video.mp4 3.45 5.34 6.32 8.12 12.34
#   -> ~/video_cropped.mp4 (five 5 s pieces one after another, 25 s)
set -euo pipefail

usage() { sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
die() { echo "error: $*" >&2; exit 1; }

DURATION=5 OUT_DIR="" COPY=0 SEPARATE=0 VIDEO="" TIMES=()

while (($#)); do
  case "$1" in
    -d|--duration) [[ $# -ge 2 ]] || die "$1 needs a value"; DURATION="$2"; shift ;;
    -o|--out)      [[ $# -ge 2 ]] || die "$1 needs a value"; OUT_DIR="$2"; shift ;;
    --copy)        COPY=1 ;;
    --separate)    SEPARATE=1 ;;
    -h|--help)     usage; exit 0 ;;
    -*)            die "unknown option: $1 (see --help)" ;;
    *)             if [[ -z "$VIDEO" ]]; then VIDEO="$1"; else TIMES+=("$1"); fi ;;
  esac
  shift
done

[[ -n "$VIDEO" && ${#TIMES[@]} -gt 0 ]] || { usage; exit 1; }
[[ -f "$VIDEO" ]] || die "video not found: $VIDEO"
[[ "$DURATION" =~ ^[0-9]+(\.[0-9]+)?$ && ! "$DURATION" =~ ^0+(\.0+)?$ ]] \
  || die "bad duration: $DURATION (expected seconds, e.g. 5 or 2.5)"
command -v ffmpeg >/dev/null || die "ffmpeg is not installed"
command -v ffprobe >/dev/null || die "ffprobe is not installed"

# "3.45" -> 225, "1.02.03" -> 3723, "45" -> 45. Returns 1 on a bad format.
to_seconds() {
  local t="${1//:/.}"
  if [[ "$t" =~ ^[0-9]+$ ]]; then
    echo $((10#$t))
  elif [[ "$t" =~ ^([0-9]+)\.([0-5][0-9])$ ]]; then
    echo $((10#${BASH_REMATCH[1]} * 60 + 10#${BASH_REMATCH[2]}))
  elif [[ "$t" =~ ^([0-9]+)\.([0-5][0-9])\.([0-5][0-9])$ ]]; then
    echo $((10#${BASH_REMATCH[1]} * 3600 + 10#${BASH_REMATCH[2]} * 60 + 10#${BASH_REMATCH[3]}))
  else
    return 1
  fi
}

# 225 -> "03m45s", 3723 -> "1h02m03s" (used in file names).
label() {
  local s=$1
  if ((s >= 3600)); then
    printf '%dh%02dm%02ds' $((s / 3600)) $((s % 3600 / 60)) $((s % 60))
  else
    printf '%02dm%02ds' $((s / 60)) $((s % 60))
  fi
}

# Check every time before cutting anything, so a typo does not leave half the work done.
STARTS=()
for t in "${TIMES[@]}"; do
  s="$(to_seconds "$t")" || die "bad time: '$t' (expected M.SS like 3.45, H.MM.SS or seconds)"
  STARTS+=("$s")
done

VIDEO_LEN="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$VIDEO")"
[[ "$VIDEO_LEN" =~ ^[0-9.]+$ ]] || die "cannot read the length of $VIDEO"

base="$(basename "$VIDEO")"
name="${base%.*}"
# Re-encoded clips are always .mp4; --copy keeps the original container.
ext="mp4"
if ((COPY)) && [[ "$base" == *.* ]]; then ext="${base##*.}"; fi
OUT_DIR="${OUT_DIR:-$(dirname "$VIDEO")}"
mkdir -p "$OUT_DIR"

COPY_CODEC=(-c copy -avoid_negative_ts make_zero)
ENCODE=(-c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p -c:a aac -b:a 192k -movflags +faststart)
FFMPEG=(ffmpeg -nostdin -hide_banner -loglevel error -y)

# Drop times past the end of the video; keep the rest in order.
SEGS=() SEG_TIMES=()
for i in "${!STARTS[@]}"; do
  s="${STARTS[$i]}"
  if awk -v s="$s" -v len="$VIDEO_LEN" 'BEGIN { exit !(s >= len) }'; then
    echo "skip ${TIMES[$i]}: the video is only $(printf '%.0f' "$VIDEO_LEN") s long" >&2
    continue
  fi
  if awk -v s="$s" -v d="$DURATION" -v len="$VIDEO_LEN" 'BEGIN { exit !(s + d > len) }'; then
    echo "note ${TIMES[$i]}: the video ends early, this piece will be shorter" >&2
  fi
  SEGS+=("$s") SEG_TIMES+=("${TIMES[$i]}")
done
((${#SEGS[@]})) || die "nothing to cut: every time is past the end of the video"

if ((SEPARATE)); then
  for i in "${!SEGS[@]}"; do
    s="${SEGS[$i]}"
    out="$OUT_DIR/${name}_cropped_$(label "$s").$ext"
    echo "${SEG_TIMES[$i]} -> $out"
    if ((COPY)); then codec=("${COPY_CODEC[@]}"); else codec=("${ENCODE[@]}"); fi
    "${FFMPEG[@]}" -ss "$s" -i "$VIDEO" -t "$DURATION" -map 0:v:0 -map '0:a?' "${codec[@]}" "$out"
  done
  echo "done: ${#SEGS[@]} clip(s) in $OUT_DIR"
  exit 0
fi

out="$OUT_DIR/${name}_cropped.$ext"
echo "merging ${#SEGS[@]} piece(s) of ${DURATION} s: ${SEG_TIMES[*]}"

if ((COPY)); then
  # Cut each piece without re-encoding, then join them with the concat demuxer.
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  for i in "${!SEGS[@]}"; do
    piece="$tmp/$(printf '%03d' "$i").$ext"
    "${FFMPEG[@]}" -ss "${SEGS[$i]}" -i "$VIDEO" -t "$DURATION" -map 0:v:0 -map '0:a?' "${COPY_CODEC[@]}" "$piece"
    printf "file '%s'\n" "$piece" >>"$tmp/list.txt"
  done
  "${FFMPEG[@]}" -f concat -safe 0 -i "$tmp/list.txt" -c copy "$out"
else
  # One pass: open the video once per piece (fast seek) and join them with the
  # concat filter, so the cuts are frame-accurate and the sound has no gaps.
  has_audio="$(ffprobe -v error -select_streams a:0 -show_entries stream=index -of csv=p=0 "$VIDEO")"
  inputs=() links=""
  for i in "${!SEGS[@]}"; do
    inputs+=(-ss "${SEGS[$i]}" -t "$DURATION" -i "$VIDEO")
    links+="[$i:v:0]"
    [[ -z "$has_audio" ]] || links+="[$i:a:0]"
  done
  if [[ -n "$has_audio" ]]; then
    graph="${links}concat=n=${#SEGS[@]}:v=1:a=1[v][a]"
    maps=(-map '[v]' -map '[a]')
  else
    graph="${links}concat=n=${#SEGS[@]}:v=1:a=0[v]"
    maps=(-map '[v]')
  fi
  "${FFMPEG[@]}" "${inputs[@]}" -filter_complex "$graph" "${maps[@]}" "${ENCODE[@]}" "$out"
fi

echo "done: $out"
