# Gắn icon + danh tính riêng cho tool trên taskbar.
# Cửa sổ giao diện thực chất là Edge/Chrome chế độ app, nên mặc định Windows coi nó là trình duyệt:
# ghim ra taskbar sẽ hiện icon trình duyệt. Ở đây ta đặt AppUserModelID riêng cho cửa sổ và cho shortcut,
# để Windows gom chúng thành một ứng dụng tên "4G Proxy Manager" với icon 4G.
$TaskbarAppId = 'MakeProxy.4GProxyManager'

Add-Type -Language CSharp -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

public static class TaskbarIdentity {
  [StructLayout(LayoutKind.Sequential, Pack = 4)]
  struct PropertyKey { public Guid fmtid; public uint pid; }

  [StructLayout(LayoutKind.Explicit)]
  struct PropVariant {
    [FieldOffset(0)] public ushort vt;
    [FieldOffset(8)] public IntPtr p;
    [FieldOffset(16)] public IntPtr pad;
  }

  [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPropertyStore {
    [PreserveSig] int GetCount(out uint c);
    [PreserveSig] int GetAt(uint i, out PropertyKey k);
    [PreserveSig] int GetValue(ref PropertyKey k, out PropVariant v);
    [PreserveSig] int SetValue(ref PropertyKey k, ref PropVariant v);
    [PreserveSig] int Commit();
  }

  [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
  class ShellLink { }

  [DllImport("shell32.dll")]
  static extern int SHGetPropertyStoreForWindow(IntPtr hwnd, ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out IPropertyStore ps);
  [DllImport("ole32.dll")]
  static extern int PropVariantClear(ref PropVariant v);
  delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);

  static readonly Guid Fmt = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");

  static void Set(IPropertyStore ps, uint pid, string value) {
    PropertyKey k = new PropertyKey { fmtid = Fmt, pid = pid };
    PropVariant v = new PropVariant { vt = 31, p = Marshal.StringToCoTaskMemUni(value) };
    try { ps.SetValue(ref k, ref v); } finally { PropVariantClear(ref v); }
  }

  static string Get(IPropertyStore ps, uint pid) {
    PropertyKey k = new PropertyKey { fmtid = Fmt, pid = pid };
    PropVariant v;
    if (ps.GetValue(ref k, out v) != 0) return "";
    try { return v.vt == 31 ? Marshal.PtrToStringUni(v.p) : ""; } finally { PropVariantClear(ref v); }
  }

  // Đặt danh tính cho mọi cửa sổ trình duyệt của tiến trình pid. Trả về số cửa sổ đã gắn.
  public static int TagWindows(int pid, string appId, string relaunch, string name, string icon) {
    List<IntPtr> found = new List<IntPtr>();
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      uint p; GetWindowThreadProcessId(h, out p);
      if (p == (uint)pid && IsWindowVisible(h)) {
        StringBuilder sb = new StringBuilder(64);
        GetClassName(h, sb, 64);
        if (sb.ToString().StartsWith("Chrome_WidgetWin")) found.Add(h);
      }
      return true;
    }, IntPtr.Zero);
    int n = 0;
    Guid iid = typeof(IPropertyStore).GUID;
    foreach (IntPtr h in found) {
      IPropertyStore ps;
      if (SHGetPropertyStoreForWindow(h, ref iid, out ps) != 0 || ps == null) continue;
      if (Get(ps, 5) != appId) {
        Set(ps, 2, relaunch);
        Set(ps, 4, name);
        Set(ps, 3, icon);
        Set(ps, 5, appId);
        ps.Commit();
      }
      n++;
      Marshal.ReleaseComObject(ps);
    }
    return n;
  }

  // Ghi AppUserModelID vào file .lnk để shortcut và cửa sổ đang chạy gom chung một nút taskbar.
  public static void TagShortcut(string lnk, string appId) {
    object link = new ShellLink();
    try {
      ((IPersistFile)link).Load(lnk, 2);
      IPropertyStore ps = (IPropertyStore)link;
      Set(ps, 5, appId);
      ps.Commit();
      ((IPersistFile)link).Save(lnk, true);
    } finally { Marshal.ReleaseComObject(link); }
  }
}
'@

# Tạo (hoặc sửa lại khi thư mục tool bị dời) shortcut có icon 4G để ghim ra taskbar / Start.
function Update-AppShortcut($root, $icon) {
  $lnk = Join-Path $root '4G Proxy Manager.lnk'
  $vbs = Join-Path $root '4G Proxy Manager.vbs'
  $wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
  $arg = "`"$vbs`""
  $sh = New-Object -ComObject WScript.Shell
  if (Test-Path $lnk) {
    $cur = $sh.CreateShortcut($lnk)
    if ($cur.Arguments -eq $arg -and $cur.IconLocation -eq "$icon,0") { return }
  }
  $s = $sh.CreateShortcut($lnk)
  $s.TargetPath = $wscript
  $s.Arguments = $arg
  $s.WorkingDirectory = $root
  $s.IconLocation = "$icon,0"
  $s.Description = '4G Proxy Manager'
  $s.Save()
  [TaskbarIdentity]::TagShortcut($lnk, $TaskbarAppId)
}

# Gắn danh tính cho cửa sổ giao diện. Trình duyệt mở cửa sổ hơi trễ nên thử lại vài lần.
function Set-AppWindowIdentity($root, $icon, $profileDir, $browserExe) {
  $vbs = Join-Path $root '4G Proxy Manager.vbs'
  $relaunch = "`"$(Join-Path $env:SystemRoot 'System32\wscript.exe')`" `"$vbs`""
  $leaf = Split-Path $browserExe -Leaf
  foreach ($i in 1..20) {
    Start-Sleep -Milliseconds 400
    $procs = Get-CimInstance Win32_Process -Filter "Name='$leaf'" -ErrorAction SilentlyContinue |
      Where-Object { $_.CommandLine -and $_.CommandLine.Contains($profileDir) -and $_.CommandLine -notmatch '--type=' }
    $n = 0
    foreach ($p in $procs) { $n += [TaskbarIdentity]::TagWindows([int]$p.ProcessId, $TaskbarAppId, $relaunch, '4G Proxy Manager', "$icon,0") }
    if ($n -gt 0) { return $true }
  }
  return $false
}
