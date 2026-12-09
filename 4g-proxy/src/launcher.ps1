# Chạy 4G Proxy Manager không hiện cửa sổ đen:
#  - server chạy ẩn
#  - giao diện mở trong cửa sổ ứng dụng riêng (Edge/Chrome chế độ app)
#  - biểu tượng ở khay hệ thống để mở lại giao diện hoặc thoát hẳn
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$root = Split-Path -Parent $PSScriptRoot
$dataDir = Join-Path $root 'data'
$port = 8686
try {
  $cfg = Get-Content (Join-Path $dataDir 'config.json') -Raw -ErrorAction Stop | ConvertFrom-Json
  if ($cfg.settings.uiPort) { $port = [int]$cfg.settings.uiPort }
} catch {}
$url = "http://127.0.0.1:$port"
$icon = Join-Path $root 'public\icon.ico'

# Icon + danh tính riêng trên taskbar (lỗi ở phần này không được làm hỏng việc mở tool).
$taskbarOk = $false
try {
  . (Join-Path $PSScriptRoot 'taskbar.ps1')
  Update-AppShortcut $root $icon
  $taskbarOk = $true
} catch {}

function Test-Server {
  try {
    $c = New-Object Net.Sockets.TcpClient
    $ar = $c.BeginConnect('127.0.0.1', $port, $null, $null)
    $ok = $ar.AsyncWaitHandle.WaitOne(400) -and $c.Connected
    $c.Close()
    return $ok
  } catch { return $false }
}

function Show-Ui {
  $browser = @(
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
  ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
  if ($browser) {
    $profileDir = Join-Path $dataDir 'webview'
    Start-Process $browser -ArgumentList "--app=$url", "--user-data-dir=`"$profileDir`"", '--window-size=1280,860', '--no-first-run', '--no-default-browser-check', '--disable-extensions'
    if ($taskbarOk) { try { [void](Set-AppWindowIdentity $root $icon $profileDir $browser) } catch {} }
  } else {
    Start-Process $url
  }
}

# Tool đang chạy sẵn rồi -> chỉ mở lại cửa sổ giao diện.
if (Test-Server) { Show-Ui; exit }

$node = (Get-Command node -ErrorAction SilentlyContinue).Source
if (-not $node) {
  [Windows.Forms.MessageBox]::Show('Chưa cài Node.js. Tải tại https://nodejs.org rồi chạy lại.', '4G Proxy Manager', 'OK', 'Error') | Out-Null
  exit 1
}

$psi = New-Object Diagnostics.ProcessStartInfo
$psi.FileName = $node
$psi.Arguments = 'server.js'
$psi.WorkingDirectory = $root
$psi.UseShellExecute = $false
$psi.CreateNoWindow = $true
$server = [Diagnostics.Process]::Start($psi)

$up = $false
foreach ($i in 1..40) {
  if ($server.HasExited) { break }
  if (Test-Server) { $up = $true; break }
  Start-Sleep -Milliseconds 250
}
if (-not $up) {
  if (-not $server.HasExited) { $server.Kill() }
  [Windows.Forms.MessageBox]::Show("Không khởi động được tool (cổng $port có thể đang bị chương trình khác dùng).", '4G Proxy Manager', 'OK', 'Error') | Out-Null
  exit 1
}

# Biểu tượng khay hệ thống
$bmp = New-Object Drawing.Bitmap 32, 32
$g = [Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = 'AntiAlias'
$g.TextRenderingHint = 'AntiAliasGridFit'
$g.Clear([Drawing.Color]::Transparent)
$g.FillEllipse((New-Object Drawing.SolidBrush ([Drawing.Color]::FromArgb(11, 122, 92))), 0, 0, 31, 31)
$fmt = New-Object Drawing.StringFormat
$fmt.Alignment = 'Center'; $fmt.LineAlignment = 'Center'
$g.DrawString('4G', (New-Object Drawing.Font 'Segoe UI', 15, ([Drawing.FontStyle]::Bold), ([Drawing.GraphicsUnit]::Pixel)), [Drawing.Brushes]::White, (New-Object Drawing.RectangleF 0, 0, 32, 32), $fmt)
$g.Dispose()

$tray = New-Object Windows.Forms.NotifyIcon
$tray.Icon = if (Test-Path $icon) { New-Object Drawing.Icon $icon, 32, 32 } else { [Drawing.Icon]::FromHandle($bmp.GetHicon()) }
$tray.Text = '4G Proxy Manager - đang chạy'
$tray.Visible = $true

$quit = {
  $tray.Visible = $false
  try { if (-not $server.HasExited) { & taskkill.exe /PID $server.Id /T /F | Out-Null } } catch {}
  [Windows.Forms.Application]::Exit()
}

$menu = New-Object Windows.Forms.ContextMenuStrip
[void]$menu.Items.Add('Mở giao diện', $null, { Show-Ui })
[void]$menu.Items.Add('-')
[void]$menu.Items.Add('Thoát (tắt toàn bộ proxy)', $null, $quit)
$tray.ContextMenuStrip = $menu
$tray.add_MouseClick({ param($s, $e) if ($e.Button -eq 'Left') { Show-Ui } })

# Server tự chết thì báo và thoát theo.
$watch = New-Object Windows.Forms.Timer
$watch.Interval = 3000
$watch.add_Tick({
  if ($server.HasExited) {
    $watch.Stop()
    $tray.ShowBalloonTip(5000, '4G Proxy Manager', 'Tool đã dừng. Mở lại để tiếp tục dùng proxy.', 'Warning')
    Start-Sleep -Seconds 4
    $tray.Visible = $false
    [Windows.Forms.Application]::Exit()
  }
})
$watch.Start()

Show-Ui
$tray.ShowBalloonTip(4000, '4G Proxy Manager', 'Đang chạy ngầm. Đóng cửa sổ thì proxy vẫn hoạt động; bấm chuột phải vào biểu tượng 4G để thoát.', 'Info')
[Windows.Forms.Application]::Run()
$tray.Dispose()
