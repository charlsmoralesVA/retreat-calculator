# Sourced by Laya's scripts (start-laya.sh, setup-ib.sh, laya-service.sh, laya-doctor.sh, the Laya app).
# Loads your saved settings from laya.env (made from laya.env.example the first time). A variable you set on the
# command line, e.g.  LAYA_PRODUCT=ES ./start-laya.sh --ib, wins over the file.
_laya_env_load() {
  local f="$1" line k v
  [ -f "$f" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|\#*) continue ;; esac
    k="${line%%=*}"; v="${line#*=}"
    [[ "$k" =~ ^[A-Z_][A-Z0-9_]*$ ]] || continue
    v="${v%\"}"; v="${v#\"}"
    [ -z "${!k+x}" ] && export "$k=$v"
  done < "$f"
}
[ -f "$ROOT/laya.env" ] || cp "$ROOT/laya.env.example" "$ROOT/laya.env" 2>/dev/null
_laya_env_load "$ROOT/laya.env"
export DOTNET_ROLL_FORWARD="${DOTNET_ROLL_FORWARD:-Major}"   # run on the newest .NET installed (your Mac has a newer one than 8)
