#!/bin/sh
# Instala la skill guardian-binaural.
#   ./install.sh                     -> ~/.claude/skills/guardian-binaural (enlace simbólico)
#   ./install.sh --project RAIZ      -> RAIZ/.claude/skills/guardian-binaural
#   ./install.sh --copy              -> copia en lugar de enlace
#   ./install.sh --hooks RAIZ        -> además instala los hooks de git de cada repo bajo RAIZ
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/skills/guardian-binaural"
DEST="${HOME}/.claude/skills"
MODE=link
HOOKS_ROOT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --project) DEST="$2/.claude/skills"; shift 2 ;;
    --copy) MODE=copy; shift ;;
    --hooks) HOOKS_ROOT="$2"; shift 2 ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "opción desconocida: $1" >&2; exit 1 ;;
  esac
done
mkdir -p "$DEST"
TARGET="$DEST/guardian-binaural"
if [ -e "$TARGET" ] || [ -L "$TARGET" ]; then
  echo "Ya existe $TARGET: no se sobrescribe. Bórralo a mano si quieres reinstalar." >&2
  exit 1
fi
if [ "$MODE" = copy ]; then cp -R "$SRC" "$TARGET"; else ln -s "$SRC" "$TARGET"; fi
echo "Skill instalada en $TARGET ($MODE)"
if [ -n "$HOOKS_ROOT" ]; then
  python3 "$SRC/scripts/guardian.py" hooks --root "$HOOKS_ROOT"
fi
