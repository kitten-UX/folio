#!/usr/bin/env bash
# Set the four GitHub Actions secrets used by android-release.yml.
# Default repository is `folio`; use `--repo <owner>/folio` if gh needs a full path.
#   bash scripts/setup_github_secrets.sh                         # 写入 folio 仓库
#   bash scripts/setup_github_secrets.sh --repo owner/folio      # 指定完整仓库路径
#   bash scripts/setup_github_secrets.sh --print                 # 打印值，改用 GitHub 网页手动添加
set -euo pipefail
cd "$(dirname "$0")/.."

REPO="${GITHUB_REPO:-folio}"
MODE="set"

while [ $# -gt 0 ]; do
  case "$1" in
    --repo)
      REPO="${2:?--repo 需要一个仓库名，例如 owner/folio}"
      shift 2
      ;;
    --print)
      MODE="print"
      shift
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 1
      ;;
  esac
done

for file in .secrets/keystore.b64 .secrets/password.txt .secrets/alias.txt; do
  if [ ! -f "$file" ]; then
    echo "缺少 $file；请先在本地生成签名密钥。" >&2
    exit 1
  fi
done

if [ "$MODE" = "print" ]; then
  cat <<'EOF'
在 GitHub 网页添加（仓库 → Settings → Secrets and variables → Actions → New repository secret）：

EOF
  echo "仓库: $REPO"
  echo
  echo "1) Name:    ANDROID_KEYSTORE_B64"
  echo "   Value:   $(cat .secrets/keystore.b64)"
  echo
  echo "2) Name:    ANDROID_KEYSTORE_PASSWORD"
  echo "   Value:   $(cat .secrets/password.txt)"
  echo
  echo "3) Name:    ANDROID_KEY_ALIAS"
  echo "   Value:   $(cat .secrets/alias.txt)"
  echo
  echo "4) Name:    ANDROID_KEY_PASSWORD"
  echo "   Value:   $(cat .secrets/password.txt)"
  echo
  echo "四个都添加完成后，运行 gh workflow run android-release.yml，或在 Actions 页面手动 Run workflow。"
  exit 0
fi

if ! command -v gh >/dev/null 2>&1; then
  cat >&2 <<'EOF'
本机没有 gh。两种方式：
1) Arch 上刷新软件包索引后安装（你的报错是镜像索引过期，404）：
     sudo pacman -Sy github-cli
   若仍 404，先 sudo pacman -Syyu，或换一个新镜像。
2) 不装 gh：直接用 --print 打印四个值，在 GitHub 网页手动添加 Secrets。
     bash scripts/setup_github_secrets.sh --print
EOF
  exit 1
fi

# If the user passed a bare repo name, make sure gh can resolve it.
if [[ "$REPO" != */* ]] && ! gh repo view "$REPO" >/dev/null 2>&1; then
  echo "找不到仓库 $REPO；请用完整路径，例如：--repo <你的GitHub用户名>/folio" >&2
  exit 1
fi

gh secret set ANDROID_KEYSTORE_B64 --repo "$REPO" < .secrets/keystore.b64
gh secret set ANDROID_KEYSTORE_PASSWORD --repo "$REPO" < .secrets/password.txt
gh secret set ANDROID_KEY_ALIAS --repo "$REPO" --body "$(cat .secrets/alias.txt)"
gh secret set ANDROID_KEY_PASSWORD --repo "$REPO" < .secrets/password.txt

echo "已写入 GitHub Secrets：$REPO"
echo "现在可以运行："
echo "  gh workflow run android-release.yml --repo $REPO"
