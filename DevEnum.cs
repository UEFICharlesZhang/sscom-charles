using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace SerialAssist
{
    // ------------------------------------------------------------------
    // 设备枚举：SetupAPI（免管理员）+ hub IOCTL（需要管理员，由提权子进程跑）
    //
    // 免管理员部分（ScanBasic）：
    //   USB  —— SetupDiGetClassDevs(enumerator = "USB" / "USBROOT")，按父设备实例 ID 串成拓扑
    //   PCIe —— SetupDiGetClassDevs(enumerator = "PCI")，DEVPKEY_PciDevice_* 读链路速度 / 宽度
    //
    // 深度扫描（RunDeepScan，在提权子进程里）：
    //   主机控制器 -> IOCTL_USB_GET_ROOT_HUB_NAME -> 逐个 hub 的端口
    //   -> IOCTL_USB_GET_NODE_CONNECTION_INFORMATION_EX / GET_DESCRIPTOR_FROM_NODE_CONNECTION
    // ------------------------------------------------------------------
    internal static class DevEnum
    {
        // ---------------- SetupAPI 常量 ----------------
        private const int DIGCF_PRESENT = 0x00000002;
        private const int DIGCF_ALLCLASSES = 0x00000004;
        private const int DIGCF_DEVICEINTERFACE = 0x00000010;

        private const int SPDRP_DEVICEDESC = 0x00000000;
        private const int SPDRP_HARDWAREID = 0x00000001;
        private const int SPDRP_SERVICE = 0x00000004;
        private const int SPDRP_CLASS = 0x00000007;
        private const int SPDRP_CLASSGUID = 0x00000008;
        private const int SPDRP_DRIVER = 0x00000009;
        private const int SPDRP_MFG = 0x0000000B;
        private const int SPDRP_FRIENDLYNAME = 0x0000000C;
        private const int SPDRP_LOCATION_INFORMATION = 0x0000000D;
        private const int SPDRP_UI_NUMBER = 0x00000010;
        private const int SPDRP_BUSNUMBER = 0x00000015;
        private const int SPDRP_ADDRESS = 0x0000001C;

        private const uint DEVPROP_TYPE_UINT32 = 0x00000007;
        private const uint DEVPROP_TYPE_STRING = 0x00000012;

        // DEVPKEY_PciDevice_* （Vista 起就有，用户态可读）
        private static readonly Guid GUID_PciDevice = new Guid("3ab22e31-8264-4b4e-9af5-a8d2d8e33e62");
        private const uint PID_PciDevice_CurrentLinkSpeed = 9;
        private const uint PID_PciDevice_CurrentLinkWidth = 10;
        private const uint PID_PciDevice_MaxLinkSpeed = 11;
        private const uint PID_PciDevice_MaxLinkWidth = 12;

        // DEVPKEY_Device_*：设备自己报的名字（pid 4）、问题代码（pid 3）、父设备（pid 8）
        private static readonly Guid GUID_BusReportedDeviceDesc = new Guid("540b947e-8b40-45bc-a8a2-6a0b894cbda2");
        private static readonly Guid GUID_Problem = new Guid("4340a6c5-93fa-4706-972c-7b648008a5a7");

        // ---------------- 结构体 ----------------
        [StructLayout(LayoutKind.Sequential)]
        private struct SP_DEVINFO_DATA
        {
            public uint cbSize;
            public Guid ClassGuid;
            public uint DevInst;
            public IntPtr Reserved;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct SP_DEVICE_INTERFACE_DATA
        {
            public uint cbSize;
            public Guid InterfaceClassGuid;
            public uint Flags;
            public IntPtr Reserved;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct DEVPROPKEY
        {
            public Guid fmtid;
            public uint pid;
        }

        // ---------------- 导入 ----------------
        [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr SetupDiGetClassDevsW(IntPtr classGuid, string enumerator,
            IntPtr hwndParent, int flags);

        [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr SetupDiGetClassDevsW(ref Guid classGuid, string enumerator,
            IntPtr hwndParent, int flags);

        [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetupDiEnumDeviceInfo(IntPtr deviceInfoSet, int memberIndex,
            ref SP_DEVINFO_DATA deviceInfoData);

        [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetupDiGetDeviceRegistryPropertyW(IntPtr deviceInfoSet,
            ref SP_DEVINFO_DATA deviceInfoData, int property, out uint propertyRegDataType,
            byte[] propertyBuffer, int propertyBufferSize, out int requiredSize);

        [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetupDiGetDevicePropertyW(IntPtr deviceInfoSet,
            ref SP_DEVINFO_DATA deviceInfoData, ref DEVPROPKEY propertyKey, out uint propertyType,
            byte[] propertyBuffer, int propertyBufferSize, out int requiredSize, int flags);

        [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetupDiGetDeviceInstanceIdW(IntPtr deviceInfoSet,
            ref SP_DEVINFO_DATA deviceInfoData, StringBuilder deviceInstanceId, int deviceInstanceIdSize,
            out int requiredSize);

        [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetupDiEnumDeviceInterfaces(IntPtr deviceInfoSet, IntPtr deviceInfoData,
            ref Guid interfaceClassGuid, int memberIndex, ref SP_DEVICE_INTERFACE_DATA deviceInterfaceData);

        [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetupDiGetDeviceInterfaceDetailW(IntPtr deviceInfoSet,
            ref SP_DEVICE_INTERFACE_DATA deviceInterfaceData, IntPtr deviceInterfaceDetailData,
            int deviceInterfaceDetailDataSize, out int requiredSize, IntPtr deviceInfoData);

        [DllImport("setupapi.dll", SetLastError = true)]
        private static extern bool SetupDiDestroyDeviceInfoList(IntPtr deviceInfoSet);

        [DllImport("cfgmgr32.dll", CharSet = CharSet.Unicode)]
        private static extern int CM_Get_Parent(out uint pdnDevInst, uint dnDevInst, int flags);

        [DllImport("cfgmgr32.dll", CharSet = CharSet.Unicode)]
        private static extern int CM_Get_Device_IDW(uint dnDevInst, StringBuilder buffer, int bufferLen, int flags);

        // ---------------- 一条设备记录 ----------------
        private sealed class Rec
        {
            public string InstanceId = "";
            public string ParentId = "";
            public uint DevInst;
            public string Desc = "";
            public string Friendly = "";
            public string Mfg = "";
            public string Service = "";
            public string Class = "";
            public string ClassGuid = "";
            public string Driver = "";
            public string Location = "";
            public string BusReported = "";
            public List<string> HardwareIds = new List<string>();
            public uint BusNumber;
            public uint Address;
            public uint UiNumber;
            public bool HasLink;
            public uint CurSpeed, CurWidth, MaxSpeed, MaxWidth;
            public uint ProblemCode;
            public bool HasProblem;

            public string Name
            {
                get
                {
                    if (!string.IsNullOrEmpty(Friendly)) return Friendly;
                    if (!string.IsNullOrEmpty(Desc)) return Desc;
                    if (!string.IsNullOrEmpty(BusReported)) return BusReported;
                    return InstanceId;
                }
            }
        }

        // ---------------- 免管理员扫描 ----------------
        public static List<DevNode> ScanBasic(out string summary)
        {
            List<Rec> usb = new List<Rec>();
            usb.AddRange(EnumByEnumerator("USBROOT"));
            usb.AddRange(EnumByEnumerator("USB"));

            List<Rec> pci = EnumByEnumerator("PCI");

            List<DevNode> roots = new List<DevNode>();
            roots.Add(BuildUsbTree(usb));
            roots.Add(BuildPciList(pci));

            summary = string.Format("USB {0} 个节点 / PCIe {1} 个设备", usb.Count, pci.Count);
            return roots;
        }

        private static List<Rec> EnumByEnumerator(string enumerator)
        {
            List<Rec> list = new List<Rec>();
            IntPtr set = SetupDiGetClassDevsW(IntPtr.Zero, enumerator, IntPtr.Zero,
                DIGCF_PRESENT | DIGCF_ALLCLASSES);
            if (set == IntPtr.Zero || set.ToInt64() == -1) return list;
            try
            {
                SP_DEVINFO_DATA data = new SP_DEVINFO_DATA();
                data.cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVINFO_DATA));
                for (int i = 0; ; i++)
                {
                    if (!SetupDiEnumDeviceInfo(set, i, ref data)) break;
                    Rec r = new Rec();
                    r.DevInst = data.DevInst;
                    r.InstanceId = GetInstanceId(set, ref data);
                    r.ParentId = GetParentId(data.DevInst);
                    r.Desc = GetRegString(set, ref data, SPDRP_DEVICEDESC);
                    r.Friendly = GetRegString(set, ref data, SPDRP_FRIENDLYNAME);
                    r.Mfg = GetRegString(set, ref data, SPDRP_MFG);
                    r.Service = GetRegString(set, ref data, SPDRP_SERVICE);
                    r.Class = GetRegString(set, ref data, SPDRP_CLASS);
                    r.ClassGuid = GetRegString(set, ref data, SPDRP_CLASSGUID);
                    r.Driver = GetRegString(set, ref data, SPDRP_DRIVER);
                    r.Location = GetRegString(set, ref data, SPDRP_LOCATION_INFORMATION);
                    r.HardwareIds = GetRegMultiString(set, ref data, SPDRP_HARDWAREID);
                    r.BusNumber = GetRegUInt32(set, ref data, SPDRP_BUSNUMBER);
                    r.Address = GetRegUInt32(set, ref data, SPDRP_ADDRESS);
                    r.UiNumber = GetRegUInt32(set, ref data, SPDRP_UI_NUMBER);
                    r.BusReported = GetPropString(set, ref data, GUID_BusReportedDeviceDesc, 4);

                    uint code;
                    if (GetPropUInt32(set, ref data, GUID_Problem, 3, out code))
                    {
                        r.ProblemCode = code;
                        r.HasProblem = code != 0;
                    }

                    uint v;
                    if (GetPropUInt32(set, ref data, GUID_PciDevice, PID_PciDevice_CurrentLinkSpeed, out v))
                    {
                        r.HasLink = true;
                        r.CurSpeed = v;
                        GetPropUInt32(set, ref data, GUID_PciDevice, PID_PciDevice_CurrentLinkWidth, out r.CurWidth);
                        GetPropUInt32(set, ref data, GUID_PciDevice, PID_PciDevice_MaxLinkSpeed, out r.MaxSpeed);
                        GetPropUInt32(set, ref data, GUID_PciDevice, PID_PciDevice_MaxLinkWidth, out r.MaxWidth);
                    }

                    if (!string.IsNullOrEmpty(r.InstanceId)) list.Add(r);
                }
            }
            finally
            {
                SetupDiDestroyDeviceInfoList(set);
            }
            return list;
        }

        // ---------------- USB 树 ----------------
        private static DevNode BuildUsbTree(List<Rec> recs)
        {
            DevNode root = new DevNode("USB");
            if (recs.Count == 0)
            {
                root.Children.Add(new DevNode("（没有 USB 设备）"));
                return root;
            }

            Dictionary<string, Rec> byId = new Dictionary<string, Rec>(StringComparer.OrdinalIgnoreCase);
            foreach (Rec r in recs) byId[r.InstanceId] = r;

            Dictionary<string, DevNode> nodes = new Dictionary<string, DevNode>(StringComparer.OrdinalIgnoreCase);
            foreach (Rec r in recs)
            {
                DevNode n = new DevNode(UsbLabel(r));
                FillCommon(n, r);
                n.Add("VID:PID", VidPid(r));
                n.Add("总线号", r.BusNumber != 0 ? r.BusNumber.ToString(CultureInfo.InvariantCulture) : "");
                n.Add("端口号", r.UiNumber != 0 ? r.UiNumber.ToString(CultureInfo.InvariantCulture) : "");
                n.Add("位置", r.Location);
                if (r.HasProblem)
                    n.Add("问题代码", string.Format("0x{0:X8}", r.ProblemCode));
                nodes[r.InstanceId] = n;
            }

            // 父设备不在 USB 枚举器里（多半是 PCI 上的主机控制器）就挂在顶层
            List<KeyValuePair<string, DevNode>> roots = new List<KeyValuePair<string, DevNode>>();
            foreach (Rec r in recs)
            {
                DevNode n = nodes[r.InstanceId];
                DevNode parent;
                if (!string.IsNullOrEmpty(r.ParentId) && nodes.TryGetValue(r.ParentId, out parent))
                    parent.Children.Add(n);
                else
                    roots.Add(new KeyValuePair<string, DevNode>(r.ParentId ?? "", n));
            }
            foreach (KeyValuePair<string, DevNode> kv in roots) root.Children.Add(kv.Value);
            return root;
        }

        private static string VidPid(Rec r)
        {
            foreach (string id in r.HardwareIds)
            {
                int v = id.IndexOf("VID_", StringComparison.OrdinalIgnoreCase);
                int p = id.IndexOf("PID_", StringComparison.OrdinalIgnoreCase);
                if (v >= 0 && p >= 0 && v + 8 <= id.Length && p + 8 <= id.Length)
                    return id.Substring(v + 4, 4).ToLowerInvariant() + ":" + id.Substring(p + 4, 4).ToLowerInvariant();
            }
            return "";
        }

        private static string UsbLabel(Rec r)
        {
            string vp = VidPid(r);
            string name = r.Name;
            if (string.IsNullOrEmpty(vp)) return name;
            return "[" + vp + "] " + name;
        }

        // ---------------- PCIe 树 ----------------
        // 用父设备实例 ID 串成树：桥（PCI-to-PCI bridge）下面的设备挂在桥节点下面；
        // 父设备不在 PCI 枚举器里的（根端口的父是 ACPI 主机桥）当根。
        private static DevNode BuildPciList(List<Rec> recs)
        {
            DevNode root = new DevNode("PCI / PCIe");
            if (recs.Count == 0)
            {
                root.Children.Add(new DevNode("（没有 PCI 设备）"));
                return root;
            }

            recs.Sort(delegate(Rec a, Rec b)
            {
                int c = a.BusNumber.CompareTo(b.BusNumber);
                if (c != 0) return c;
                c = a.Address.CompareTo(b.Address);
                if (c != 0) return c;
                return string.Compare(a.InstanceId, b.InstanceId, StringComparison.OrdinalIgnoreCase);
            });

            Dictionary<string, DevNode> byId = new Dictionary<string, DevNode>(StringComparer.OrdinalIgnoreCase);
            List<DevNode> nodes = new List<DevNode>();
            foreach (Rec r in recs)
            {
                DevNode n = new DevNode(PciLabel(r));
                FillCommon(n, r);
                n.Add("VEN:DEV", VenDev(r));
                n.Add("位置", r.Location);
                if (r.BusNumber != 0 || r.Address != 0)
                    n.Add("总线/地址", string.Format("bus {0}, address 0x{1:X}", r.BusNumber, r.Address));
                if (r.HasLink)
                    n.Add("PCIe 链路", string.Format("current {0} x{1} / max {2} x{3}",
                        LinkSpeed(r.CurSpeed), r.CurWidth, LinkSpeed(r.MaxSpeed), r.MaxWidth));
                if (r.HasProblem)
                    n.Add("问题代码", string.Format("0x{0:X8}", r.ProblemCode));
                if (!string.IsNullOrEmpty(r.ParentId))
                    n.Add("父设备", r.ParentId);
                nodes.Add(n);
                if (!byId.ContainsKey(r.InstanceId)) byId.Add(r.InstanceId, n);
            }

            // 只认「父设备也在 PCI 枚举器里」的情况
            Dictionary<string, string> parentOf = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (Rec r in recs)
            {
                if (string.IsNullOrEmpty(r.ParentId)) continue;
                if (string.Equals(r.ParentId, r.InstanceId, StringComparison.OrdinalIgnoreCase)) continue;
                if (byId.ContainsKey(r.ParentId)) parentOf[r.InstanceId] = r.ParentId;
            }

            // 保险：父链绕回自己就断开（PnP 父子关系本来无环，纯防御）
            foreach (Rec r in recs)
            {
                string id = r.InstanceId;
                if (!parentOf.ContainsKey(id)) continue;
                string cur = parentOf[id];
                for (int guard = 0; guard < 64; guard++)
                {
                    if (string.Equals(cur, id, StringComparison.OrdinalIgnoreCase)) { parentOf.Remove(id); break; }
                    string next;
                    if (!parentOf.TryGetValue(cur, out next)) break;
                    cur = next;
                }
            }

            // 先全部挂到根上（保持 bus/address 排序），再把有父的挪到父节点下面
            for (int i = 0; i < nodes.Count; i++) root.Children.Add(nodes[i]);
            for (int i = 0; i < recs.Count; i++)
            {
                string pid;
                if (!parentOf.TryGetValue(recs[i].InstanceId, out pid)) continue;
                DevNode p;
                if (!byId.TryGetValue(pid, out p)) continue;
                root.Children.Remove(nodes[i]);
                p.Children.Add(nodes[i]);
            }

            // 有下级的节点标出下级数量，一眼能看出哪些是桥
            foreach (DevNode n in nodes)
                if (n.Children.Count > 0)
                    n.Text += string.Format("  [+{0}]", n.Children.Count);
            return root;
        }

        private static string VenDev(Rec r)
        {
            foreach (string id in r.HardwareIds)
            {
                int v = id.IndexOf("VEN_", StringComparison.OrdinalIgnoreCase);
                int d = id.IndexOf("DEV_", StringComparison.OrdinalIgnoreCase);
                if (v >= 0 && d >= 0 && v + 8 <= id.Length && d + 8 <= id.Length)
                    return id.Substring(v + 4, 4).ToLowerInvariant() + ":" + id.Substring(d + 4, 4).ToLowerInvariant();
            }
            return "";
        }

        // 节点文字前面带 [bus:device.function]，树状显示时一眼能看出层次
        private static string PciLabel(Rec r)
        {
            string prefix = "";
            if (r.BusNumber != 0 || r.Address != 0)
                prefix = string.Format("[{0}:{1}.{2}] ",
                    r.BusNumber.ToString("X2"), ((r.Address >> 16) & 0xFF).ToString("X2"),
                    (r.Address & 0xFF).ToString("X"));
            string loc = r.Location;
            if (loc.StartsWith("PCI bus", StringComparison.OrdinalIgnoreCase))
                return prefix + r.Name + "  (" + loc + ")";
            return prefix + r.Name;
        }

        // DEVPKEY_PciDevice_*LinkSpeed 的取值（1..6 = Gen1..Gen6），附原始数值
        private static string LinkSpeed(uint v)
        {
            switch (v)
            {
                case 1: return "Gen1 2.5GT/s (1)";
                case 2: return "Gen2 5.0GT/s (2)";
                case 3: return "Gen3 8.0GT/s (3)";
                case 4: return "Gen4 16.0GT/s (4)";
                case 5: return "Gen5 32.0GT/s (5)";
                case 6: return "Gen6 64.0GT/s (6)";
                default: return v == 0 ? "-" : ("0x" + v.ToString("X"));
            }
        }

        private static void FillCommon(DevNode n, Rec r)
        {
            n.Add("名称", r.Name);
            n.Add("厂商", r.Mfg);
            n.Add("设备自报名", r.BusReported);
            n.Add("类别", r.Class);
            n.Add("服务", r.Service);
            n.Add("驱动", r.Driver);
            n.Add("实例 ID", r.InstanceId);
            if (r.HardwareIds.Count > 0)
                n.Add("硬件 ID", string.Join(" | ", r.HardwareIds.ToArray()));
        }

        // ---------------- 属性读取 ----------------
        private static string GetInstanceId(IntPtr set, ref SP_DEVINFO_DATA data)
        {
            StringBuilder sb = new StringBuilder(512);
            int req;
            if (!SetupDiGetDeviceInstanceIdW(set, ref data, sb, sb.Capacity, out req)) return "";
            return sb.ToString();
        }

        private static string GetParentId(uint devInst)
        {
            uint parent;
            if (CM_Get_Parent(out parent, devInst, 0) != 0) return "";
            StringBuilder sb = new StringBuilder(512);
            if (CM_Get_Device_IDW(parent, sb, sb.Capacity, 0) != 0) return "";
            return sb.ToString();
        }

        private static string TrimNul(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            int i = s.IndexOf('\0');
            if (i >= 0) s = s.Substring(0, i);
            return s.Trim();
        }

        private static string GetRegString(IntPtr set, ref SP_DEVINFO_DATA data, int prop)
        {
            int req;
            uint type;
            SetupDiGetDeviceRegistryPropertyW(set, ref data, prop, out type, null, 0, out req);
            if (req <= 0) return "";
            byte[] buf = new byte[req];
            if (!SetupDiGetDeviceRegistryPropertyW(set, ref data, prop, out type, buf, buf.Length, out req))
                return "";
            return TrimNul(Encoding.Unicode.GetString(buf, 0, Math.Min(req, buf.Length)));
        }

        private static List<string> GetRegMultiString(IntPtr set, ref SP_DEVINFO_DATA data, int prop)
        {
            List<string> list = new List<string>();
            int req;
            uint type;
            SetupDiGetDeviceRegistryPropertyW(set, ref data, prop, out type, null, 0, out req);
            if (req <= 0) return list;
            byte[] buf = new byte[req];
            if (!SetupDiGetDeviceRegistryPropertyW(set, ref data, prop, out type, buf, buf.Length, out req))
                return list;
            string all = Encoding.Unicode.GetString(buf, 0, Math.Min(req, buf.Length));
            foreach (string s in all.Split('\0'))
            {
                string t = s.Trim();
                if (t.Length > 0) list.Add(t);
            }
            return list;
        }

        private static uint GetRegUInt32(IntPtr set, ref SP_DEVINFO_DATA data, int prop)
        {
            int req;
            uint type;
            byte[] buf = new byte[4];
            if (!SetupDiGetDeviceRegistryPropertyW(set, ref data, prop, out type, buf, buf.Length, out req))
                return 0;
            if (req < 4) return 0;
            return BitConverter.ToUInt32(buf, 0);
        }

        private static bool GetPropUInt32(IntPtr set, ref SP_DEVINFO_DATA data, Guid fmtid, uint pid, out uint value)
        {
            value = 0;
            DEVPROPKEY key = new DEVPROPKEY();
            key.fmtid = fmtid;
            key.pid = pid;
            uint type;
            int req;
            byte[] buf = new byte[4];
            if (!SetupDiGetDevicePropertyW(set, ref data, ref key, out type, buf, buf.Length, out req, 0))
                return false;
            if (type != DEVPROP_TYPE_UINT32 || req < 4) return false;
            value = BitConverter.ToUInt32(buf, 0);
            return true;
        }

        private static string GetPropString(IntPtr set, ref SP_DEVINFO_DATA data, Guid fmtid, uint pid)
        {
            DEVPROPKEY key = new DEVPROPKEY();
            key.fmtid = fmtid;
            key.pid = pid;
            uint type;
            int req;
            SetupDiGetDevicePropertyW(set, ref data, ref key, out type, null, 0, out req, 0);
            if (req <= 0) return "";
            byte[] buf = new byte[req];
            if (!SetupDiGetDevicePropertyW(set, ref data, ref key, out type, buf, buf.Length, out req, 0))
                return "";
            if (type != DEVPROP_TYPE_STRING) return "";
            return TrimNul(Encoding.Unicode.GetString(buf, 0, Math.Min(req, buf.Length)));
        }

        // 设备接口路径（深度扫描用）：\\?\usb#vid_xxxx&pid_xxxx#...#{guid}
        private static string GetInterfacePath(IntPtr set, ref SP_DEVICE_INTERFACE_DATA ifData)
        {
            int req;
            SetupDiGetDeviceInterfaceDetailW(set, ref ifData, IntPtr.Zero, 0, out req, IntPtr.Zero);
            if (req <= 0) return "";
            IntPtr buf = Marshal.AllocHGlobal(req);
            try
            {
                Marshal.WriteInt32(buf, IntPtr.Size == 8 ? 8 : 6);   // SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize
                if (!SetupDiGetDeviceInterfaceDetailW(set, ref ifData, buf, req, out req, IntPtr.Zero))
                    return "";
                return Marshal.PtrToStringUni(IntPtr.Add(buf, 4)) ?? "";
            }
            finally
            {
                Marshal.FreeHGlobal(buf);
            }
        }

        // 枚举某个设备接口类下所有设备的接口路径（深度扫描用它找主机控制器）
        internal static List<string> EnumInterfacePaths(Guid interfaceClass)
        {
            List<string> list = new List<string>();
            Guid cls = interfaceClass;
            IntPtr set = SetupDiGetClassDevsW(ref cls, null, IntPtr.Zero,
                DIGCF_PRESENT | DIGCF_DEVICEINTERFACE);
            if (set == IntPtr.Zero || set.ToInt64() == -1) return list;
            try
            {
                SP_DEVICE_INTERFACE_DATA ifData = new SP_DEVICE_INTERFACE_DATA();
                ifData.cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVICE_INTERFACE_DATA));
                for (int i = 0; ; i++)
                {
                    if (!SetupDiEnumDeviceInterfaces(set, IntPtr.Zero, ref cls, i, ref ifData)) break;
                    string path = GetInterfacePath(set, ref ifData);
                    if (!string.IsNullOrEmpty(path)) list.Add(path);
                }
            }
            finally
            {
                SetupDiDestroyDeviceInfoList(set);
            }
            return list;
        }

        // ---------------- 驱动键 -> 设备属性（深度扫描用它把 hub IOCTL 拿到的驱动键换成名字） ----------------
        internal sealed class DevProps
        {
            public string InstanceId = "";
            public string Desc = "";
            public string Friendly = "";
            public string Mfg = "";
            public string Service = "";
            public string Class = "";
            public string Location = "";
            public string BusReported = "";
            public List<string> HwIds = new List<string>();
            public uint BusNumber;
            public uint Address;

            public string Name
            {
                get
                {
                    if (!string.IsNullOrEmpty(Friendly)) return Friendly;
                    if (!string.IsNullOrEmpty(Desc)) return Desc;
                    if (!string.IsNullOrEmpty(BusReported)) return BusReported;
                    return InstanceId;
                }
            }
        }

        internal static Dictionary<string, DevProps> BuildDriverKeyMap()
        {
            Dictionary<string, DevProps> map =
                new Dictionary<string, DevProps>(StringComparer.OrdinalIgnoreCase);
            IntPtr set = SetupDiGetClassDevsW(IntPtr.Zero, null, IntPtr.Zero,
                DIGCF_PRESENT | DIGCF_ALLCLASSES);
            if (set == IntPtr.Zero || set.ToInt64() == -1) return map;
            try
            {
                SP_DEVINFO_DATA data = new SP_DEVINFO_DATA();
                data.cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVINFO_DATA));
                for (int i = 0; ; i++)
                {
                    if (!SetupDiEnumDeviceInfo(set, i, ref data)) break;
                    string driver = GetRegString(set, ref data, SPDRP_DRIVER);
                    if (string.IsNullOrEmpty(driver)) continue;
                    DevProps p = new DevProps();
                    p.InstanceId = GetInstanceId(set, ref data);
                    p.Desc = GetRegString(set, ref data, SPDRP_DEVICEDESC);
                    p.Friendly = GetRegString(set, ref data, SPDRP_FRIENDLYNAME);
                    p.Mfg = GetRegString(set, ref data, SPDRP_MFG);
                    p.Service = GetRegString(set, ref data, SPDRP_SERVICE);
                    p.Class = GetRegString(set, ref data, SPDRP_CLASS);
                    p.Location = GetRegString(set, ref data, SPDRP_LOCATION_INFORMATION);
                    p.BusReported = GetPropString(set, ref data, GUID_BusReportedDeviceDesc, 4);
                    p.HwIds = GetRegMultiString(set, ref data, SPDRP_HARDWAREID);
                    p.BusNumber = GetRegUInt32(set, ref data, SPDRP_BUSNUMBER);
                    p.Address = GetRegUInt32(set, ref data, SPDRP_ADDRESS);
                    map[driver] = p;
                }
            }
            finally
            {
                SetupDiDestroyDeviceInfoList(set);
            }
            return map;
        }

        // ---------------- 深度扫描（提权子进程） ----------------
        // USB 换成 hub IOCTL 的结果，PCIe 仍然用免管理员那套
        public static List<DevNode> ScanDeep(out bool accessDenied)
        {
            string summary;
            List<DevNode> basic = ScanBasic(out summary);
            List<DevNode> roots = UsbDeep.Scan(out accessDenied);
            if (basic.Count > 1) roots.Add(basic[1]);
            return roots;
        }

        public static void RunDeepScan(string outPath)
        {
            List<DevNode> roots = new List<DevNode>();
            try
            {
                roots = UsbDeep.Scan();
            }
            catch (Exception ex)
            {
                DevNode err = new DevNode("深度扫描失败");
                err.Add("原因", ex.Message);
                roots.Add(err);
            }
            try
            {
                File.WriteAllText(outPath, DevNode.Serialize(roots), new UTF8Encoding(false));
            }
            catch { }
        }
    }
}
