using System;
using System.Collections.Generic;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;

namespace SerialAssist
{
    // ------------------------------------------------------------------
    // USB 深度扫描：直接跟 hub / 主机控制器说话，拿 USBView 那一层的拓扑、端口、速度、
    // 供电和描述符。全部走 usbioctl.h 的 IOCTL，需要管理员权限（hub 设备对象只给
    // 管理员写访问），所以由 DevEnum.RunDeepScan 在提权的子进程里调用。
    //
    // 数值来源：WDK usbioctl.h / usbiodef.h 的 CTL_CODE(FILE_DEVICE_USB=0x22, fn,
    // METHOD_BUFFERED, FILE_ANY_ACCESS) = 0x00220000 | (fn << 2)，并与微软公开的
    // IOCTL 数值表逐条核对过。结构体在 usbioctl.h / usbspec.h 里是 pshpack1，
    // 所以这里统一用字节缓冲 + 手工偏移，不用 Marshal 的结构体（union 和变长数组不好处理）。
    // ------------------------------------------------------------------
    internal static class UsbDeep
    {
        // ---- IOCTL 数值 ----
        // 注意：GET_ROOT_HUB_NAME 和 GET_NODE_INFORMATION 数值相同，靠目标设备区分
        // （前者发给主机控制器，后者发给 hub）。
        private const uint IOCTL_USB_GET_ROOT_HUB_NAME = 0x00220408;
        private const uint IOCTL_USB_GET_NODE_INFORMATION = 0x00220408;
        private const uint IOCTL_USB_GET_NODE_CONNECTION_INFORMATION = 0x0022040C;
        private const uint IOCTL_USB_GET_DESCRIPTOR_FROM_NODE_CONNECTION = 0x00220410;
        private const uint IOCTL_USB_GET_NODE_CONNECTION_NAME = 0x00220414;
        private const uint IOCTL_USB_GET_NODE_CONNECTION_DRIVERKEY_NAME = 0x00220420;
        private const uint IOCTL_GET_HCD_DRIVERKEY_NAME = 0x00220424;
        private const uint IOCTL_USB_GET_NODE_CONNECTION_INFORMATION_EX = 0x00220448;
        private const uint IOCTL_USB_GET_HUB_CAPABILITIES_EX = 0x00220450;
        private const uint IOCTL_USB_GET_HUB_INFORMATION_EX = 0x00220454;
        private const uint IOCTL_USB_GET_PORT_CONNECTOR_PROPERTIES = 0x00220458;
        private const uint IOCTL_USB_GET_NODE_CONNECTION_INFORMATION_EX_V2 = 0x0022045C;

        private static readonly Guid GUID_DEVINTERFACE_USB_HOST_CONTROLLER =
            new Guid("3abf6f2d-71c4-462a-8a92-1e6861e6af27");

        private const uint GENERIC_WRITE = 0x40000000;
        private const uint FILE_SHARE_WRITE = 0x00000002;
        private const uint OPEN_EXISTING = 3;

        // ---- 结构体大小（usbioctl.h / usbspec.h，pshpack1） ----
        private const int NODE_INFO_SIZE = 76;          // USB_NODE_INFORMATION
        private const int CONN_INFO_SIZE = 35;          // USB_NODE_CONNECTION_INFORMATION(_EX)
        private const int PIPE_INFO_SIZE = 11;          // USB_PIPE_INFO
        private const int MAX_PIPES = 30;               // USBView 用的管道上限
        private const int CONN_BUF_SIZE = CONN_INFO_SIZE + PIPE_INFO_SIZE * MAX_PIPES;  // 365
        private const int CONN_V2_SIZE = 16;            // USB_NODE_CONNECTION_INFORMATION_EX_V2
        private const int NAME_STRUCT_SIZE = 10;        // USB_NODE_CONNECTION_(DRIVERKEY_)NAME
        private const int ROOT_HUB_NAME_SIZE = 6;       // USB_ROOT_HUB_NAME
        private const int HUB_INFO_EX_SIZE = 77;        // USB_HUB_INFORMATION_EX
        private const int PORT_CONNECTOR_SIZE = 18;     // USB_PORT_CONNECTOR_PROPERTIES
        private const int DESC_REQ_HEADER = 12;         // USB_DESCRIPTOR_REQUEST 头部
        private const int MAX_STRING_DESC = 255;

        // ---- 描述符类型 ----
        private const byte DESC_DEVICE = 0x01;
        private const byte DESC_CONFIG = 0x02;
        private const byte DESC_STRING = 0x03;
        private const byte DESC_INTERFACE = 0x04;
        private const byte DESC_ENDPOINT = 0x05;
        private const byte DESC_BOS = 0x0F;

        // ---- P/Invoke ----
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr CreateFileW(string fileName, uint desiredAccess, uint shareMode,
            IntPtr securityAttributes, uint creationDisposition, uint flagsAndAttributes, IntPtr templateFile);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool DeviceIoControl(IntPtr device, uint controlCode, byte[] inBuffer,
            int inBufferSize, byte[] outBuffer, int outBufferSize, out int bytesReturned, IntPtr overlapped);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr handle);

        private static readonly IntPtr INVALID_HANDLE = new IntPtr(-1);

        // ---------------- 入口 ----------------
        // 实测：Windows 11 上普通用户也能用 GENERIC_WRITE 打开主机控制器和 hub 并下发这些
        // IOCTL，所以默认就在本进程里直接扫；只有真的被拒绝（err=5）才让调用方去提权。
        private static bool _accessDenied;

        public static List<DevNode> Scan()
        {
            bool denied;
            return Scan(out denied);
        }

        public static List<DevNode> Scan(out bool accessDenied)
        {
            _accessDenied = false;
            List<DevNode> roots = new List<DevNode>();

            bool admin;
            try
            {
                admin = new WindowsPrincipal(WindowsIdentity.GetCurrent())
                    .IsInRole(WindowsBuiltInRole.Administrator);
            }
            catch { admin = false; }

            DevNode top = new DevNode("USB（深度扫描）");
            top.Add("权限", admin ? "管理员" : "普通用户");
            top.Add("扫描时间", DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture));
            roots.Add(top);

            Dictionary<string, DevEnum.DevProps> byDriver = DevEnum.BuildDriverKeyMap();
            List<string> hcPaths = DevEnum.EnumInterfacePaths(GUID_DEVINTERFACE_USB_HOST_CONTROLLER);
            if (hcPaths.Count == 0)
            {
                DevNode n = new DevNode("没有找到 USB 主机控制器");
                // 原因一律不翻译：给原始 API 名 / 错误码，方便和 USBView、微软文档对照
                n.Add("原因", "SetupDiGetClassDevs(GUID_DEVINTERFACE_USB_HOST_CONTROLLER) returned no device interface");
                top.Children.Add(n);
                accessDenied = _accessDenied;
                return roots;
            }

            foreach (string path in hcPaths)
            {
                top.Children.Add(ScanHostController(path, byDriver));
            }
            accessDenied = _accessDenied;
            return roots;
        }

        private static DevNode ScanHostController(string path, Dictionary<string, DevEnum.DevProps> byDriver)
        {
            DevNode hc = new DevNode("主机控制器");
            hc.Add("设备路径", path);

            IntPtr h = CreateFileW(path, GENERIC_WRITE, FILE_SHARE_WRITE, IntPtr.Zero,
                OPEN_EXISTING, 0, IntPtr.Zero);
            if (h == INVALID_HANDLE)
            {
                int err = Marshal.GetLastWin32Error();
                hc.Text = "主机控制器（CreateFile failed）";
                hc.Add("错误", "CreateFile failed, Win32 error " + err);
                if (err == 5) _accessDenied = true;
                return hc;
            }

            try
            {
                string driverKey = GetHcdDriverKeyName(h);
                hc.Add("驱动键", driverKey);
                DevEnum.DevProps p;
                if (!string.IsNullOrEmpty(driverKey) && byDriver.TryGetValue(driverKey, out p))
                {
                    hc.Text = "主机控制器: " + p.Name;
                    hc.Add("名称", p.Name);
                    hc.Add("厂商", p.Mfg);
                    hc.Add("服务", p.Service);
                    hc.Add("类别", p.Class);
                    hc.Add("位置", p.Location);
                    if (p.HwIds.Count > 0) hc.Add("硬件 ID", string.Join(" | ", p.HwIds.ToArray()));
                    if (p.BusNumber != 0 || p.Address != 0)
                        hc.Add("总线/地址", string.Format("bus {0}, device {1}, function {2}",
                            p.BusNumber, (p.Address >> 16) & 0xFFFF, p.Address & 0xFFFF));
                }

                string rootHub = GetRootHubName(h);
                hc.Add("根 hub", rootHub);
                if (string.IsNullOrEmpty(rootHub))
                {
                    hc.Add("原因", "IOCTL_USB_GET_ROOT_HUB_NAME returned no name");
                    return hc;
                }
                EnumerateHub(hc, rootHub, null, byDriver, true);
            }
            finally
            {
                CloseHandle(h);
            }
            return hc;
        }

        // ---------------- hub ----------------
        private static void EnumerateHub(DevNode parent, string hubName, DevEnum.DevProps props,
            Dictionary<string, DevEnum.DevProps> byDriver, bool isRoot)
        {
            string devName = "\\\\.\\" + hubName;
            IntPtr h = CreateFileW(devName, GENERIC_WRITE, FILE_SHARE_WRITE, IntPtr.Zero,
                OPEN_EXISTING, 0, IntPtr.Zero);
            if (h == INVALID_HANDLE)
            {
                int err = Marshal.GetLastWin32Error();
                DevNode e = new DevNode("hub（CreateFile failed）");
                e.Add("设备路径", devName);
                e.Add("错误", "CreateFile failed, Win32 error " + err);
                if (err == 5) _accessDenied = true;
                parent.Children.Add(e);
                return;
            }

            try
            {
                byte[] info = new byte[NODE_INFO_SIZE];
                WriteU32(info, 0, 0);   // NodeType = UsbHub
                int n;
                if (!DeviceIoControl(h, IOCTL_USB_GET_NODE_INFORMATION, info, info.Length,
                        info, info.Length, out n, IntPtr.Zero) || n < NODE_INFO_SIZE)
                {
                    DevNode e = new DevNode("hub（IOCTL_USB_GET_NODE_INFORMATION failed）");
                    e.Add("设备路径", devName);
                    e.Add("错误", "IOCTL_USB_GET_NODE_INFORMATION failed, Win32 error " + Marshal.GetLastWin32Error());
                    parent.Children.Add(e);
                    return;
                }

                // USB_HUB_INFORMATION 在偏移 4：USB_HUB_DESCRIPTOR(71) + HubIsBusPowered
                int descLen = info[4];
                int descType = info[5];
                int numPorts = info[6];
                int hubChar = info[7] | (info[8] << 8);
                int powerOnToGood = info[9];
                int controlCurrent = info[10];
                bool busPowered = info[75] != 0;

                DevNode hub = new DevNode(isRoot ? "根 Hub" : "Hub");
                if (props != null) hub.Text = (isRoot ? "根 Hub: " : "Hub: ") + props.Name;
                hub.Add("设备路径", devName);
                if (props != null)
                {
                    hub.Add("名称", props.Name);
                    hub.Add("厂商", props.Mfg);
                    hub.Add("服务", props.Service);
                    hub.Add("实例 ID", props.InstanceId);
                    if (props.HwIds.Count > 0) hub.Add("硬件 ID", string.Join(" | ", props.HwIds.ToArray()));
                }
                hub.Add("描述符", string.Format("bDescriptorLength {0}, bDescriptorType 0x{1:X2}", descLen, descType));
                hub.Add("端口数", numPorts.ToString(CultureInfo.InvariantCulture));
                hub.Add("特性", DecodeHubCharacteristics(hubChar));
                hub.Add("上电到稳定", (powerOnToGood * 2).ToString(CultureInfo.InvariantCulture) + " ms");
                hub.Add("控制电流", controlCurrent.ToString(CultureInfo.InvariantCulture) + " mA");
                hub.Add("供电方式", busPowered ? "Bus-Powered (HubIsBusPowered = 1)" : "Self-Powered (HubIsBusPowered = 0)");

                // Vista+：hub 能力
                byte[] cap = new byte[4];
                if (DeviceIoControl(h, IOCTL_USB_GET_HUB_CAPABILITIES_EX, cap, cap.Length,
                        cap, cap.Length, out n, IntPtr.Zero) && n >= 4)
                    hub.Add("能力", DecodeHubCapFlags(ReadU32(cap, 0)));

                // Win8+：hub 类型 / 最高端口号（老系统上失败就算了）
                byte[] hex = new byte[HUB_INFO_EX_SIZE];
                if (DeviceIoControl(h, IOCTL_USB_GET_HUB_INFORMATION_EX, hex, hex.Length,
                        hex, hex.Length, out n, IntPtr.Zero) && n >= HUB_INFO_EX_SIZE)
                {
                    uint hubType = ReadU32(hex, 0);
                    int highest = hex[4] | (hex[5] << 8);
                    hub.Add("Hub 类型", HubTypeName(hubType));
                    hub.Add("最高端口号", highest.ToString(CultureInfo.InvariantCulture));
                }

                parent.Children.Add(hub);
                EnumerateHubPorts(hub, h, numPorts, byDriver);
            }
            finally
            {
                CloseHandle(h);
            }
        }

        // ---------------- 端口（1 起） ----------------
        private static void EnumerateHubPorts(DevNode hubNode, IntPtr hHub, int numPorts,
            Dictionary<string, DevEnum.DevProps> byDriver)
        {
            for (int idx = 1; idx <= numPorts; idx++)
            {
                DevNode port = new DevNode("[端口 " + idx + "]");
                hubNode.Children.Add(port);

                byte[] conn = new byte[CONN_BUF_SIZE];
                WriteU32(conn, 0, (uint)idx);
                int n;
                bool isEx = DeviceIoControl(hHub, IOCTL_USB_GET_NODE_CONNECTION_INFORMATION_EX,
                    conn, conn.Length, conn, conn.Length, out n, IntPtr.Zero);
                if (!isEx)
                {
                    conn = new byte[CONN_BUF_SIZE];
                    WriteU32(conn, 0, (uint)idx);
                    if (!DeviceIoControl(hHub, IOCTL_USB_GET_NODE_CONNECTION_INFORMATION,
                            conn, conn.Length, conn, conn.Length, out n, IntPtr.Zero))
                    {
                        port.Text = "[端口 " + idx + "] IOCTL failed";
                        port.Add("错误", "IOCTL_USB_GET_NODE_CONNECTION_INFORMATION(_EX) failed, Win32 error "
                            + Marshal.GetLastWin32Error());
                        continue;
                    }
                }
                if (n < CONN_INFO_SIZE)
                {
                    port.Text = "[端口 " + idx + "] short buffer";
                    port.Add("原因", "returned " + n.ToString(CultureInfo.InvariantCulture) + " bytes, expected >= " + CONN_INFO_SIZE);
                    continue;
                }

                // ---- 设备描述符（偏移 4，18 字节） ----
                int bcdUSB = conn[6] | (conn[7] << 8);
                int devClass = conn[8];
                int devSubClass = conn[9];
                int devProtocol = conn[10];
                int maxPacket0 = conn[11];
                int idVendor = conn[12] | (conn[13] << 8);
                int idProduct = conn[14] | (conn[15] << 8);
                int bcdDevice = conn[16] | (conn[17] << 8);
                int iManufacturer = conn[18];
                int iProduct = conn[19];
                int iSerial = conn[20];
                int numConfigs = conn[21];

                int configValue = conn[22];
                int speed = isEx ? conn[23] : (conn[23] != 0 ? 0 : 1);   // 非 EX 只有 LowSpeed
                bool isHub = conn[24] != 0;
                int devAddress = conn[25] | (conn[26] << 8);
                uint openPipes = ReadU32(conn, 27);
                uint status = ReadU32(conn, 31);

                // ---- V2：超速 / 超速+ 的真实状态（Win8+） ----
                uint v2Flags = 0;
                uint v2Protocols = 0;
                bool hasV2 = false;
                byte[] v2 = new byte[CONN_V2_SIZE];
                WriteU32(v2, 0, (uint)idx);
                WriteU32(v2, 4, (uint)CONN_V2_SIZE);
                WriteU32(v2, 8, 0x00000004);   // SupportedUsbProtocols.Usb300 = 1（Win8 上必须置）
                if (DeviceIoControl(hHub, IOCTL_USB_GET_NODE_CONNECTION_INFORMATION_EX_V2,
                        v2, v2.Length, v2, v2.Length, out n, IntPtr.Zero) && n >= CONN_V2_SIZE)
                {
                    hasV2 = true;
                    v2Protocols = ReadU32(v2, 8);
                    v2Flags = ReadU32(v2, 12);
                    // hub 驱动不会把超速报成超速，按 USBView 的做法用 V2 的「正在以…运行」位覆盖。
                    // 只升不降，避免和 EX 里已经报出来的速度打架。
                    if ((v2Flags & 0x4) != 0 && speed < 4) speed = 4;       // SuperSpeedPlus
                    else if ((v2Flags & 0x1) != 0 && speed < 3) speed = 3;  // SuperSpeed
                }

                // ---- 端口连接器属性（Win8+）：Type-C / 用户可插拔 ----
                string connector = GetPortConnectorInfo(hHub, idx);

                string statusText = ConnectionStatusName(status) + " (" + status.ToString(CultureInfo.InvariantCulture) + ")";
                string driverKey = "";
                DevEnum.DevProps props = null;
                if (status != 0)
                {
                    driverKey = GetConnectionName(hHub, IOCTL_USB_GET_NODE_CONNECTION_DRIVERKEY_NAME, idx);
                    if (!string.IsNullOrEmpty(driverKey)) byDriver.TryGetValue(driverKey, out props);
                }

                string desc = props != null ? props.Name : "";
                port.Text = "[端口 " + idx + "] " + statusText + (desc.Length > 0 ? " : " + desc : "");

                port.Add("连接状态", statusText);
                port.Add("驱动键", driverKey);
                if (props != null)
                {
                    port.Add("名称", props.Name);
                    port.Add("厂商", props.Mfg);
                    port.Add("服务", props.Service);
                    port.Add("类别", props.Class);
                    port.Add("位置", props.Location);
                    port.Add("实例 ID", props.InstanceId);
                    if (props.HwIds.Count > 0) port.Add("硬件 ID", string.Join(" | ", props.HwIds.ToArray()));
                }
                if (connector.Length > 0) port.Add("连接器", connector);
                if (status == 0) continue;   // 空端口到此为止

                port.Add("速度", SpeedName(speed));
                port.Add("设备地址", devAddress.ToString(CultureInfo.InvariantCulture));
                port.Add("是否 hub", isHub ? "yes (DeviceIsHub = 1)" : "no (DeviceIsHub = 0)");
                port.Add("打开的管道数", openPipes.ToString(CultureInfo.InvariantCulture));
                port.Add("当前配置值", configValue.ToString(CultureInfo.InvariantCulture));

                if (hasV2)
                {
                    port.Add("支持协议", DecodeProtocols(v2Protocols));
                    // 这几个位是驱动对「这条连接」的报告，实测纯 2.0 设备也可能带上「支持超速」，
                    // 所以原样列出并附上原始值，不替驱动做判断。
                    port.Add("V2 连接标志", DecodeV2Flags(v2Flags));
                }

                port.Add("VID:PID", string.Format("{0:x4}:{1:x4}", idVendor, idProduct));
                port.Add("设备描述符", string.Format(
                    "bcdUSB {0:x2}.{1:x2}, bDeviceClass 0x{2:X2} {3}, bDeviceSubClass 0x{4:X2}, bDeviceProtocol 0x{5:X2}",
                    bcdUSB >> 8, bcdUSB & 0xFF, devClass, UsbClassName(devClass), devSubClass, devProtocol));
                port.Add("bMaxPacketSize0", maxPacket0.ToString(CultureInfo.InvariantCulture));
                port.Add("设备版本", string.Format("{0:x2}.{1:x2}", bcdDevice >> 8, bcdDevice & 0xFF));
                port.Add("配置数", numConfigs.ToString(CultureInfo.InvariantCulture));

                // 打开的管道（端点描述符）
                int pipes = (int)Math.Min(openPipes, (uint)MAX_PIPES);
                for (int i = 0; i < pipes; i++)
                {
                    int o = CONN_INFO_SIZE + i * PIPE_INFO_SIZE;
                    if (o + PIPE_INFO_SIZE > n) break;
                    if (conn[o] < 7 || conn[o + 1] != DESC_ENDPOINT) continue;
                    port.Add("管道 " + (i + 1), DescribeEndpoint(conn[o + 2], conn[o + 3],
                        conn[o + 4] | (conn[o + 5] << 8), conn[o + 6]));
                }

                // ---- 字符串描述符 ----
                ushort langId = GetFirstLanguageId(hHub, idx);
                if (langId != 0)
                {
                    if (iManufacturer != 0) port.Add("制造商", GetString(hHub, idx, iManufacturer, langId));
                    if (iProduct != 0) port.Add("产品", GetString(hHub, idx, iProduct, langId));
                    if (iSerial != 0) port.Add("序列号", GetString(hHub, idx, iSerial, langId));
                }
                else
                {
                    port.Add("字符串描述符", "no language ID (GET_DESCRIPTOR_STRING / GET_LANGUAGE_ID failed)");
                }

                // ---- 配置描述符 ----
                byte[] cfg = GetConfigDescriptor(hHub, idx);
                if (cfg != null)
                {
                    AddConfigNodes(port, hHub, idx, cfg, langId, bcdUSB);
                }

                // ---- BOS（USB 2.0 以上才有） ----
                if (bcdUSB > 0x0200)
                {
                    byte[] bos = GetBosDescriptor(hHub, idx);
                    if (bos != null) AddBosInfo(port, bos);
                }

                // ---- 下挂的 hub：递归 ----
                if (isHub)
                {
                    string extName = GetConnectionName(hHub, IOCTL_USB_GET_NODE_CONNECTION_NAME, idx);
                    if (!string.IsNullOrEmpty(extName))
                        EnumerateHub(port, extName, props, byDriver, false);
                }
            }
        }

        // ---------------- 配置描述符 -> 接口 / 端点 ----------------
        private static void AddConfigNodes(DevNode port, IntPtr hHub, int idx, byte[] cfg,
            ushort langId, int bcdUSB)
        {
            int total = cfg[2] | (cfg[3] << 8);
            int numIf = cfg[4];
            int cfgValue = cfg[5];
            int iConfiguration = cfg[6];
            int attr = cfg[7];
            int maxPower = cfg[8];

            DevNode cfgNode = new DevNode("配置 " + cfgValue);
            cfgNode.Add("总长度", total.ToString(CultureInfo.InvariantCulture));
            cfgNode.Add("接口数", numIf.ToString(CultureInfo.InvariantCulture));
            cfgNode.Add("属性", string.Format("0x{0:X2}: Self-Powered {1}, Remote Wakeup {2}", attr,
                (attr & 0x40) != 0 ? "yes" : "no",
                (attr & 0x20) != 0 ? "yes" : "no"));
            // USB 3.0 起 MaxPower 的单位是 8 mA，之前是 2 mA
            int unit = bcdUSB >= 0x0300 ? 8 : 2;
            cfgNode.Add("最大电流", (maxPower * unit).ToString(CultureInfo.InvariantCulture) + " mA");
            if (iConfiguration != 0 && langId != 0)
                cfgNode.Add("配置名", GetString(hHub, idx, iConfiguration, langId));

            DevNode curIf = null;
            int off = 0;
            while (off + 2 <= cfg.Length)
            {
                int len = cfg[off];
                int type = cfg[off + 1];
                if (len < 2 || off + len > cfg.Length) break;
                if (type == DESC_INTERFACE && len >= 9)
                {
                    int ifNum = cfg[off + 2];
                    int alt = cfg[off + 3];
                    int numEp = cfg[off + 4];
                    int cls = cfg[off + 5];
                    int sub = cfg[off + 6];
                    int proto = cfg[off + 7];
                    int iIf = cfg[off + 8];
                    curIf = new DevNode(string.Format("接口 {0}（alt {1}）{2}", ifNum, alt, UsbClassName(cls)));
                    curIf.Add("端点数", numEp.ToString(CultureInfo.InvariantCulture));
                    curIf.Add("类别", string.Format("0x{0:X2} {1}", cls, UsbClassName(cls)));
                    curIf.Add("子类", string.Format("0x{0:X2}", sub));
                    curIf.Add("协议", string.Format("0x{0:X2}", proto));
                    if (iIf != 0 && langId != 0)
                        curIf.Add("接口名", GetString(hHub, idx, iIf, langId));
                    cfgNode.Children.Add(curIf);
                }
                else if (type == DESC_ENDPOINT && len >= 7 && curIf != null)
                {
                    int addr = cfg[off + 2];
                    curIf.Add("端点 0x" + addr.ToString("X2"),
                        DescribeEndpoint(addr, cfg[off + 3], cfg[off + 4] | (cfg[off + 5] << 8), cfg[off + 6]));
                }
                off += len;
            }
            port.Children.Add(cfgNode);
        }

        private static void AddBosInfo(DevNode port, byte[] bos)
        {
            int total = bos[2] | (bos[3] << 8);
            int numCaps = bos[4];
            port.Add("BOS", string.Format("wTotalLength {0}, bNumDeviceCaps {1}", total, numCaps));

            int off = 5;
            int seen = 0;
            while (off + 3 <= bos.Length && seen < numCaps)
            {
                int len = bos[off];
                int type = bos[off + 1];
                if (len < 3 || off + len > bos.Length) break;
                int capType = bos[off + 2];
                // 注意：len == 3 时载荷长度为 0，BitConverter.ToString(b, b.Length, 0) 会抛异常
                string raw = len > 3 ? BitConverter.ToString(bos, off + 3, len - 3).Replace('-', ' ') : "-";
                port.Add("设备能力 " + (seen + 1),
                    string.Format("{0} (bDevCapabilityType 0x{1:X2}, bLength {2}, data {3})",
                        BosCapName(capType), capType, len, raw));

                if (capType == 0x02 && len >= 4)
                {
                    // USB 2.0 Extension：bmAttributes 只有 bit1 = LPMCapable（usbspec.h）
                    int attr = bos[off + 3];
                    port.Add("  LPMCapable", (attr & 0x02) != 0 ? "yes" : "no");
                }
                else if (capType == 0x03 && len >= 8)
                {
                    // SuperSpeed USB：bSSCapabilities / bU1DevExitLat / wU2DevExitLat / bLinkPowerBudget
                    int ssCap = bos[off + 3];
                    int u1 = bos[off + 4];
                    int u2 = bos[off + 5] | (bos[off + 6] << 8);
                    int budget = bos[off + 7];
                    // usbspec.h：USB_DEVICE_CAPABILITY_SUPERSPEED_BMATTRIBUTES_RESERVED_MASK = 0xFD，
                    // 只有 bit1 = LTM Capable；这里没有 U1 / U2 位，原先按三位解码是错的。
                    port.Add("  bSSCapabilities", string.Format("0x{0:X2}: LTM Capable {1}",
                        ssCap, (ssCap & 0x02) != 0 ? "yes" : "no"));
                    port.Add("  bU1DevExitLat", u1 <= 0x0A ? "less than 10 us (0x" + u1.ToString("X2") + ")"
                        : (u1 - 0x0A) + " us (0x" + u1.ToString("X2") + ")");
                    port.Add("  wU2DevExitLat", u2 <= 0x07FF ? "less than 2048 us (0x" + u2.ToString("X3") + ")"
                        : (u2 - 0x0800) + " us (0x" + u2.ToString("X3") + ")");
                    port.Add("  bLinkPowerBudget", "0x" + budget.ToString("X2"));
                }
                else if (capType == 0x05 && len >= 20)
                {
                    // Platform：bReserved(1) + PlatformCapabilityUUID(16) + 厂商数据
                    byte[] uuid = new byte[16];
                    Array.Copy(bos, off + 4, uuid, 0, 16);
                    port.Add("  平台 UUID", new Guid(uuid).ToString("D") + PlatformName(uuid));
                }
                else if (capType == 0x04 && len >= 20)
                {
                    // Container ID：bReserved(1) + ContainerID(16)
                    byte[] cid = new byte[16];
                    Array.Copy(bos, off + 4, cid, 0, 16);
                    port.Add("  Container ID", new Guid(cid).ToString("D"));
                }
                off += len;
                seen++;
            }
        }

        // ---------------- 描述符读取 ----------------
        private static bool GetDescriptor(IntPtr hHub, int connIndex, byte descType, byte descIndex,
            ushort langId, int requestLen, out byte[] data)
        {
            data = null;
            int size = DESC_REQ_HEADER + requestLen;
            byte[] buf = new byte[size];
            WriteU32(buf, 0, (uint)connIndex);
            buf[4] = 0x80;   // bmRequest：设备到主机（USBD 也会自己填）
            buf[5] = 0x06;   // bRequest：GET_DESCRIPTOR
            WriteU16(buf, 6, (ushort)((descType << 8) | descIndex));
            WriteU16(buf, 8, langId);
            WriteU16(buf, 10, (ushort)requestLen);
            int n;
            if (!DeviceIoControl(hHub, IOCTL_USB_GET_DESCRIPTOR_FROM_NODE_CONNECTION,
                    buf, buf.Length, buf, buf.Length, out n, IntPtr.Zero)) return false;
            if (n <= DESC_REQ_HEADER + 1 || n > buf.Length) return false;
            int len = n - DESC_REQ_HEADER;
            data = new byte[len];
            Array.Copy(buf, DESC_REQ_HEADER, data, 0, len);
            return true;
        }

        private static byte[] GetConfigDescriptor(IntPtr hHub, int connIndex)
        {
            byte[] d;
            if (!GetDescriptor(hHub, connIndex, DESC_CONFIG, 0, 0, 9, out d)) return null;
            if (d.Length < 9 || d[1] != DESC_CONFIG) return null;
            int total = d[2] | (d[3] << 8);
            if (total < 9) return null;
            if (!GetDescriptor(hHub, connIndex, DESC_CONFIG, 0, 0, total, out d)) return null;
            if (d.Length < 9 || d[1] != DESC_CONFIG) return null;
            return d;
        }

        private static byte[] GetBosDescriptor(IntPtr hHub, int connIndex)
        {
            byte[] d;
            if (!GetDescriptor(hHub, connIndex, DESC_BOS, 0, 0, 5, out d)) return null;
            if (d.Length < 5 || d[1] != DESC_BOS) return null;
            int total = d[2] | (d[3] << 8);
            if (total < 5) return null;
            if (!GetDescriptor(hHub, connIndex, DESC_BOS, 0, 0, total, out d)) return null;
            if (d.Length < 5 || d[1] != DESC_BOS) return null;
            return d;
        }

        private static ushort GetFirstLanguageId(IntPtr hHub, int connIndex)
        {
            byte[] d;
            if (!GetDescriptor(hHub, connIndex, DESC_STRING, 0, 0, MAX_STRING_DESC, out d)) return 0;
            if (d.Length < 4 || d[1] != DESC_STRING) return 0;
            int bLen = d[0];
            if (bLen < 4 || bLen > d.Length) return 0;
            int count = (bLen - 2) / 2;
            if (count <= 0) return 0;
            return (ushort)(d[2] | (d[3] << 8));
        }

        private static string GetString(IntPtr hHub, int connIndex, int descIndex, ushort langId)
        {
            byte[] d;
            if (!GetDescriptor(hHub, connIndex, DESC_STRING, (byte)descIndex, langId, MAX_STRING_DESC, out d))
                return "";
            if (d.Length < 4 || d[1] != DESC_STRING) return "";
            int bLen = d[0];
            if (bLen < 4 || bLen > d.Length) return "";
            int bytes = bLen - 2;
            if (bytes <= 0) return "";
            return Encoding.Unicode.GetString(d, 2, bytes).TrimEnd('\0').Trim();
        }

        // ---------------- 变长名字（两次调用） ----------------
        private static string GetRootHubName(IntPtr h)
        {
            byte[] buf = new byte[ROOT_HUB_NAME_SIZE];
            int n;
            if (!DeviceIoControl(h, IOCTL_USB_GET_ROOT_HUB_NAME, null, 0, buf, buf.Length,
                    out n, IntPtr.Zero)) return "";
            uint actual = ReadU32(buf, 0);
            if (actual <= ROOT_HUB_NAME_SIZE || actual > 4096) return "";
            byte[] big = new byte[actual];
            if (!DeviceIoControl(h, IOCTL_USB_GET_ROOT_HUB_NAME, null, 0, big, big.Length,
                    out n, IntPtr.Zero)) return "";
            return ReadUnicode(big, 4, (int)actual - 4);
        }

        private static string GetHcdDriverKeyName(IntPtr h)
        {
            byte[] buf = new byte[ROOT_HUB_NAME_SIZE];
            int n;
            if (!DeviceIoControl(h, IOCTL_GET_HCD_DRIVERKEY_NAME, null, 0, buf, buf.Length,
                    out n, IntPtr.Zero)) return "";
            uint actual = ReadU32(buf, 0);
            if (actual <= ROOT_HUB_NAME_SIZE || actual > 4096) return "";
            byte[] big = new byte[actual];
            if (!DeviceIoControl(h, IOCTL_GET_HCD_DRIVERKEY_NAME, null, 0, big, big.Length,
                    out n, IntPtr.Zero)) return "";
            return ReadUnicode(big, 4, (int)actual - 4);
        }

        private static string GetConnectionName(IntPtr hHub, uint code, int connIndex)
        {
            byte[] buf = new byte[NAME_STRUCT_SIZE];
            WriteU32(buf, 0, (uint)connIndex);
            int n;
            if (!DeviceIoControl(hHub, code, buf, buf.Length, buf, buf.Length, out n, IntPtr.Zero)) return "";
            uint actual = ReadU32(buf, 4);
            if (actual <= NAME_STRUCT_SIZE || actual > 4096) return "";
            byte[] big = new byte[actual];
            WriteU32(big, 0, (uint)connIndex);   // 大缓冲上必须重新设一遍
            if (!DeviceIoControl(hHub, code, big, big.Length, big, big.Length, out n, IntPtr.Zero)) return "";
            return ReadUnicode(big, 8, (int)actual - 8);
        }

        private static string GetPortConnectorInfo(IntPtr hHub, int connIndex)
        {
            byte[] buf = new byte[PORT_CONNECTOR_SIZE];
            WriteU32(buf, 0, (uint)connIndex);
            int n;
            if (!DeviceIoControl(hHub, IOCTL_USB_GET_PORT_CONNECTOR_PROPERTIES, buf, buf.Length,
                    buf, buf.Length, out n, IntPtr.Zero)) return "";
            uint actual = ReadU32(buf, 4);
            if (actual > PORT_CONNECTOR_SIZE && actual < 4096)
            {
                byte[] big = new byte[actual];
                WriteU32(big, 0, (uint)connIndex);
                if (!DeviceIoControl(hHub, IOCTL_USB_GET_PORT_CONNECTOR_PROPERTIES, big, big.Length,
                        big, big.Length, out n, IntPtr.Zero)) return "";
                buf = big;
                if (n < PORT_CONNECTOR_SIZE) return "";
            }
            else if (n < PORT_CONNECTOR_SIZE) return "";

            uint props = ReadU32(buf, 8);
            List<string> parts = new List<string>();
            // USB_PORT_PROPERTIES（usbioctl.h）位域名
            if ((props & 0x1) != 0) parts.Add("PortIsUserConnectable");
            if ((props & 0x2) != 0) parts.Add("PortIsDebugCapable");
            if ((props & 0x4) != 0) parts.Add("PortHasMultipleCompanions");
            if ((props & 0x8) != 0) parts.Add("PortConnectorIsTypeC");
            if (parts.Count == 0) return "";
            return string.Format("0x{0:X}: ", props) + string.Join(", ", parts.ToArray());
        }

        // ---------------- 小工具 ----------------
        private static void WriteU32(byte[] b, int o, uint v)
        {
            b[o] = (byte)(v & 0xFF);
            b[o + 1] = (byte)((v >> 8) & 0xFF);
            b[o + 2] = (byte)((v >> 16) & 0xFF);
            b[o + 3] = (byte)((v >> 24) & 0xFF);
        }

        private static void WriteU16(byte[] b, int o, ushort v)
        {
            b[o] = (byte)(v & 0xFF);
            b[o + 1] = (byte)((v >> 8) & 0xFF);
        }

        private static uint ReadU32(byte[] b, int o)
        {
            return (uint)(b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24));
        }

        private static string ReadUnicode(byte[] b, int offset, int byteLen)
        {
            if (offset < 0 || byteLen <= 0 || offset + byteLen > b.Length) return "";
            if ((byteLen & 1) != 0) byteLen--;
            string s = Encoding.Unicode.GetString(b, offset, byteLen);
            int z = s.IndexOf('\0');
            if (z >= 0) s = s.Substring(0, z);
            return s.Trim();
        }

        private static string DescribeEndpoint(int addr, int attr, int maxPacket, int interval)
        {
            string dir = (addr & 0x80) != 0 ? "IN" : "OUT";
            int tt = attr & 0x03;
            string type = tt == 0 ? "Control" : tt == 1 ? "Isochronous" : tt == 2 ? "Bulk" : "Interrupt";
            string s = string.Format("{0} {1} (bmAttributes 0x{2:X2}), MaxPacket {3}, Interval {4}",
                dir, type, attr, maxPacket & 0x7FF, interval);
            if (tt == 1)
            {
                int sync = (attr >> 2) & 0x03;
                string syncName = sync == 0 ? "No Synchronization" : sync == 1 ? "Asynchronous"
                    : sync == 2 ? "Adaptive" : "Synchronous";
                int usage = (attr >> 4) & 0x03;
                string usageName = usage == 0 ? "Data" : usage == 1 ? "Feedback"
                    : usage == 2 ? "Implicit Feedback Data" : "Reserved";
                s += string.Format(", Synchronization {0} ({1}), Usage {2} ({3})", syncName, sync, usageName, usage);
            }
            if ((maxPacket & 0x1800) != 0)
                s += string.Format(", HSmux {0} (additional transactions per microframe)",
                    (maxPacket >> 11) & 0x03);
            return s;
        }

        // wHubCharacteristics：USB 2.0 规范 Table 11-13 的原始措辞 + 原始值
        private static string DecodeHubCharacteristics(int v)
        {
            List<string> parts = new List<string>();
            int lpsm = v & 0x03;
            parts.Add(lpsm == 0 ? "Ganged power switching (0)"
                : lpsm == 1 ? "Individual port power switching (1)" : "Reserved power switching mode (" + lpsm + ")");
            if ((v & 0x04) != 0) parts.Add("Compound device");
            int ocp = (v >> 3) & 0x03;
            parts.Add(ocp == 0 ? "Global over-current protection (0)"
                : ocp == 1 ? "Individual port over-current protection (1)" : "Reserved over-current mode (" + ocp + ")");
            int tt = (v >> 5) & 0x03;
            parts.Add("TT think time " + (tt == 0 ? "32" : tt == 1 ? "64" : tt == 2 ? "96" : "128") + " FS bit times (" + tt + ")");
            if ((v & 0x80) != 0) parts.Add("Port indicators supported");
            return string.Format("0x{0:X4}: ", v) + string.Join(", ", parts.ToArray());
        }

        // USB_HUB_CAP_FLAGS（usbioctl.h）位域名
        private static string DecodeHubCapFlags(uint f)
        {
            List<string> parts = new List<string>();
            if ((f & 0x01) != 0) parts.Add("HubIsHighSpeedCapable");
            if ((f & 0x02) != 0) parts.Add("HubIsHighSpeed");
            if ((f & 0x04) != 0) parts.Add("HubIsMultiTtCapable");
            if ((f & 0x08) != 0) parts.Add("HubIsMultiTt");
            if ((f & 0x10) != 0) parts.Add("HubIsRoot");
            if ((f & 0x20) != 0) parts.Add("HubIsArmedWakeOnConnect");
            if ((f & 0x40) != 0) parts.Add("HubIsBusPowered");
            return string.Format("0x{0:X}: ", f) + (parts.Count == 0 ? "(none)" : string.Join(", ", parts.ToArray()));
        }

        // USB_PROTOCOLS（usbioctl.h）位域名
        private static string DecodeProtocols(uint p)
        {
            List<string> parts = new List<string>();
            if ((p & 0x1) != 0) parts.Add("Usb110");
            if ((p & 0x2) != 0) parts.Add("Usb200");
            if ((p & 0x4) != 0) parts.Add("Usb300");
            return string.Format("0x{0:X}: ", p) + (parts.Count == 0 ? "(none)" : string.Join(", ", parts.ToArray()));
        }

        // USB_NODE_CONNECTION_INFORMATION_EX_V2_FLAGS（usbioctl.h）位域名
        private static string DecodeV2Flags(uint f)
        {
            List<string> parts = new List<string>();
            if ((f & 0x01) != 0) parts.Add("DeviceIsOperatingAtSuperSpeedOrHigher");
            if ((f & 0x02) != 0) parts.Add("DeviceIsSuperSpeedCapableOrHigher");
            if ((f & 0x04) != 0) parts.Add("DeviceIsOperatingAtSuperSpeedPlusOrHigher");
            if ((f & 0x08) != 0) parts.Add("DeviceIsSuperSpeedPlusCapableOrHigher");
            return string.Format("0x{0:X}: ", f) + (parts.Count == 0 ? "(none)" : string.Join(", ", parts.ToArray()));
        }

        // USB_HUB_TYPE（usbioctl.h）
        private static string HubTypeName(uint t)
        {
            switch (t)
            {
                case 1: return "UsbRootHub (1)";
                case 2: return "Usb20Hub (2)";
                case 3: return "Usb30Hub (3)";
                default: return "Unknown (" + t + ")";
            }
        }

        // USB_DEVICE_SPEED（usbspec.h）：UsbLowSpeed / UsbFullSpeed / UsbHighSpeed / UsbSuperSpeed。
        // 4 不在这个枚举里，是从 V2 标志「DeviceIsOperatingAtSuperSpeedPlusOrHigher」推出来的。
        private static string SpeedName(int s)
        {
            switch (s)
            {
                case 0: return "UsbLowSpeed (0) 1.5 Mbps";
                case 1: return "UsbFullSpeed (1) 12 Mbps";
                case 2: return "UsbHighSpeed (2) 480 Mbps";
                case 3: return "UsbSuperSpeed (3) 5 Gbps";
                case 4: return "SuperSpeedPlus (4) 10 Gbps [derived from V2 flag]";
                default: return "Unknown (" + s + ")";
            }
        }

        // USB_CONNECTION_STATUS（usbioctl.h）的原始枚举名，不翻译：
        // 这是驱动报告的连接失败原因，自己翻成中文会和 USBView / 微软文档对不上。
        private static string ConnectionStatusName(uint s)
        {
            switch (s)
            {
                case 0: return "NoDeviceConnected";
                case 1: return "DeviceConnected";
                case 2: return "DeviceFailedEnumeration";
                case 3: return "DeviceGeneralFailure";
                case 4: return "DeviceCausedOvercurrent";
                case 5: return "DeviceNotEnoughPower";
                case 6: return "DeviceNotEnoughBandwidth";
                case 7: return "DeviceHubNestedTooDeeply";
                case 8: return "DeviceInLegacyHub";
                case 9: return "DeviceEnumerating";
                case 10: return "DeviceReset";
                default: return "Unknown";
            }
        }

        // bDevCapabilityType：取值与 usbspec.h 的 USB_DEVICE_CAPABILITY_* 一致。
        // 没在头文件里查到的取值不猜名字，只给原始字节。
        private static string BosCapName(int t)
        {
            switch (t)
            {
                case 0x01: return "Wireless USB";
                case 0x02: return "USB 2.0 Extensions";
                case 0x03: return "SuperSpeed USB";
                case 0x04: return "Container ID";
                case 0x05: return "Platform";
                case 0x06: return "Power Delivery";
                case 0x07: return "Battery Info";
                case 0x08: return "PD Consumer Port";
                case 0x09: return "PD Provider Port";
                case 0x0A: return "SuperSpeedPlus USB";
                case 0x0B: return "Precision Time Measurement";
                case 0x0D: return "Billboard";
                default: return "Unknown";
            }
        }

        // 平台能力 UUID：只认 usbspec.h 里的 GUID_USB_MSOS20_PLATFORM_CAPABILITY_ID，其余原样显示
        private static string PlatformName(byte[] uuid)
        {
            Guid g = new Guid(uuid);
            if (g == new Guid("d8dd60df-4589-4cc7-9cd2-659d9e648a9f")) return " (GUID_USB_MSOS20_PLATFORM_CAPABILITY_ID)";
            return "";
        }

        // bDeviceClass / bInterfaceClass：usbspec.h 的 USB_DEVICE_CLASS_*，0x12 来自 usb.org 的
        // Defined Class Codes 表。原先这张表从 0x0C 起整体错位一格（0x0D 才是 Content Security）。
        internal static string UsbClassName(int c)
        {
            switch (c)
            {
                case 0x00: return "USB_DEVICE_CLASS_RESERVED";
                case 0x01: return "Audio";
                case 0x02: return "Communications and CDC Control";
                case 0x03: return "Human Interface Device";
                case 0x05: return "Physical Interface";
                case 0x06: return "Image";
                case 0x07: return "Printer";
                case 0x08: return "Mass Storage";
                case 0x09: return "Hub";
                case 0x0A: return "CDC Data";
                case 0x0B: return "Smart Card";
                case 0x0D: return "Content Security";
                case 0x0E: return "Video";
                case 0x0F: return "Personal Healthcare";
                case 0x10: return "Audio/Video";
                case 0x11: return "Billboard";
                case 0x12: return "USB Type-C Bridge";
                case 0xDC: return "Diagnostic Device";
                case 0xE0: return "Wireless Controller";
                case 0xEF: return "Miscellaneous";
                case 0xFE: return "Application Specific";
                case 0xFF: return "Vendor Specific";
                default: return "Unknown";
            }
        }
    }
}
