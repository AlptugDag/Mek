#!/bin/bash
# Mek kurulumu (legacy ~/.jarvis dizinini kullanır). Eski ayrı ajanları durdurur.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
J="$HOME/.jarvis"; BIN="$HOME/.local/bin"; LA="$HOME/Library/LaunchAgents"; U=$(id -u)
LSREG=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

[ "$(uname -m)" = arm64 ] || { echo "Apple Silicon gerekli."; exit 1; }
command -v swiftc >/dev/null || {
  echo "swiftc bulunamadı. Önce Command Line Tools kurun:  xcode-select --install" >&2
  exit 1
}

# --- ClamAV (isteğe bağlı) --------------------------------------------------
# Eskiden clamav kurulu değilken $CONF.sample da bulunmadığı için sed hata
# veriyor ve `set -e` yüzünden kurulumun tamamı yarıda kalıyordu.
if command -v brew >/dev/null; then
  brew list clamav >/dev/null 2>&1 || brew install clamav || echo "ClamAV kurulamadı; virüs taraması devre dışı kalacak."
  CONF=/opt/homebrew/etc/clamav/freshclam.conf
  if [ ! -f "$CONF" ] && [ -f "$CONF.sample" ]; then
    sed 's/^Example/#Example/' "$CONF.sample" > "$CONF"
  fi
fi

# --- dosyalar ---------------------------------------------------------------
mkdir -p "$J/jarvisd" "$J/ai" "$J/state" "$J/legacy" "$BIN" "$LA"
# Kaldırılan eski modülleri kurulu kopyadan da temizle:
rm -f "$J/jarvisd/project_timemachine.py" "$J/jarvisd/kurgu.py" "$J/jarvisd/rough_cut.py" \
      "$J/jarvisd/multicam_director.py" "$J/jarvisd/viral_hook.py" "$J/jarvisd/vision_color.py" \
      "$J/jarvisd/premiere_gateway.py" "$J/jarvisd/neural_conductor.py"
cp "$SRC"/jarvisd/*.py "$SRC"/jarvisd/*.sh "$J/jarvisd/"
cp "$SRC/jarvis.py" "$J/"
[ -f "$SRC/assets/mek.png" ] && cp "$SRC/assets/mek.png" "$J/mek.png"
[ -f "$SRC/ui/Mek.icns" ] && cp "$SRC/ui/Mek.icns" "$J/Mek.icns"
# bin/ içindeki her şey kopyalanır ve çalıştırılabilir yapılır. Dosya adlarını
# tek tek saymak, bin/ içeriği her değiştiğinde kurulumu bozuyordu.
for f in "$SRC"/bin/*; do
  [ -f "$f" ] || continue          # __pycache__ gibi dizinleri atla
  install -m 755 "$f" "$BIN/$(basename "$f")"
done
ln -sf jarvis "$BIN/mek"

# --- Apple Intelligence köprüsü --------------------------------------------
cp "$SRC/ai/jarvis-ai.swift" "$J/ai/jarvis-ai.swift"
(swiftc -O "$SRC/ai/jarvis-ai.swift" -o "$J/ai/jarvis-ai.tmp" && mv -f "$J/ai/jarvis-ai".tmp "$J/ai/jarvis-ai") \
  || echo "Apple Intelligence köprüsü derlenemedi (hazır cümlelerle çalışır)."

# --- Arayüz yok ----------------------------------------------------------
# Mek tamamen arka planda çalışır; menü çubuğu / Mek.app kurulmaz, eskisi kaldırılır.
launchctl bootout "gui/$U/com.alptug.mek.ui" 2>/dev/null || true
[ -f "$LA/com.alptug.mek.ui.plist" ] && mv "$LA/com.alptug.mek.ui.plist" "$J/legacy/"
rm -rf /Applications/Mek.app "$J/mek-menubar"
# Eski Ultra-Scratch RAM-Disk bağları daemon ilk açılışta SSD'ye geri taşınır.

# --- python ortamı ----------------------------------------------------------
[ -x "$J/venv/bin/python" ] || "$(command -v python3.11 || command -v python3)" -m venv "$J/venv"
"$J/venv/bin/pip" install -q --upgrade pip
"$J/venv/bin/pip" install -q -r "$SRC/requirements.txt"

# --- eski ajanları temizle --------------------------------------------------
for l in jarvis.periodic jarvis.startup keepawake-videoapps smart-cleaner mek; do
  launchctl bootout "gui/$U/com.alptug.$l" 2>/dev/null || true
  [ -f "$LA/com.alptug.$l.plist" ] && mv "$LA/com.alptug.$l.plist" "$J/legacy/"
done
# Eski Kestirmeler tabanlı Siri köprüsü artık kullanılmıyor.
rm -f "$BIN/install_siri_shortcut.sh"

# --- launchd servisleri -----------------------------------------------------
sed "s|__HOME__|$HOME|g" "$SRC/launchd/com.alptug.jarvis.plist" > "$LA/com.alptug.jarvis.plist"
# macOS izinleri (Tam Disk Erişimi, Takvim) başlatılan ikiliye bağlanır: venv başlatıcısı yerine
# doğrudan Python.app çalıştırılır, venv __PYVENV_LAUNCHER__ ile korunur. İzin listesine bu Python.app eklenir.
PYAPP_BIN="$(dirname "$("$J/venv/bin/python" -c 'import sys,os;print(os.path.realpath(sys.executable))')")/../Resources/Python.app/Contents/MacOS/Python"
if [ -x "$PYAPP_BIN" ]; then
  PYAPP_BIN="$(cd "$(dirname "$PYAPP_BIN")" && pwd)/Python"
  /usr/libexec/PlistBuddy -c "Set :ProgramArguments:0 $PYAPP_BIN" \
    -c "Add :EnvironmentVariables:__PYVENV_LAUNCHER__ string $J/venv/bin/python" "$LA/com.alptug.jarvis.plist"
fi

for label in com.alptug.jarvis; do
  launchctl bootout "gui/$U/$label" 2>/dev/null || true
done
sleep 2
launchctl bootstrap "gui/$U" "$LA/com.alptug.jarvis.plist"


cat <<'EOF'

Mek kuruldu.

Mek arka planda çalışır; arayüzü yoktur, yalnızca bildirim gönderir.
Komut satırı: mek durum | mek brifing | mek depolama

Çöp Sepeti ve korumalı önbellekleri temizleyebilmesi için Mek'in Python'una
Sistem Ayarları > Gizlilik ve Güvenlik > Tam Disk Erişimi verin.

Diğer AI ajanlar için MCP kaydı:
  mek mcp kur

Sistem alanı ve güç profilleri için bir kez:
  sudo bash ~/.jarvis/jarvisd/install_privileged.sh
EOF
