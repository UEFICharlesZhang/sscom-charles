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
                n.Add("提示", "枚举 GUID_DEVINTERFACE_USB_HOST_CONTROLLER 失败，或者机器上没有 USB 控制器");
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
                hc.Text = "主机控制器（无法打开）";
                hc.Add("错误", "CreateFile 失败，Win32 错误 " + err + "（5 = 拒绝访问，需要管理员）");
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
                    hc.Add("提示", "根 hub 已移除或已停止");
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
                DevNode e = new DevNode("无法打开 hub");
                e.Add("设备路径", devName);
                e.Add("错误", "CreateFile 失败，Win32 错误 " + err);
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
                    DevNode e = new DevNode("无法读取 hub 信息");
                    e.Add("设备路径", devName);
                    e.Add("错误", "IOCTL_USB_GET_NODE_INFORMATION 失败，Win32 错误 " + Marshal.GetLastWin32Error());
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
                hub.Add("描述符", string.Format("长度 {0}，类型 0x{1:X2}", descLen, descType));
                hub.Add("端口数", numPorts.ToString(CultureInfo.InvariantCulture));
                hub.Add("特性", DecodeHubCharacteristics(hubChar));
                hub.Add("上电到稳定", (powerOnToGood * 2).ToString(CultureInfo.InvariantCulture) + " ms");
                hub.Add("控制电流", controlCurrent.ToString(CultureInfo.InvariantCulture) + " mA");
                hub.Add("供电方式", busPowered ? "总线供电" : "自供电");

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
                        port.Text = "[端口 " + idx + "] 无法读取";
                        port.Add("错误", "GET_NODE_CONNECTION_INFORMATION(_EX) 失败，Win32 错误 "
                            + Marshal.GetLastWin32Error());
                        continue;
                    }
                }
                if (n < CONN_INFO_SIZE)
                {
                    port.Text = "[端口 " + idx + "] 返回数据太短";
                    port.Add("返回字节", n.ToString(CultureInfo.InvariantCulture));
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

                string statusText = ConnectionStatusName(status);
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
                port.Add("是否 hub", isHub ? "是" : "否");
                port.Add("打开的管道数", openPipes.ToString(CultureInfo.InvariantCulture));
                port.Add("当前配置值", configValue.ToString(CultureInfo.InvariantCulture));

                if (hasV2)
                {
                    port.Add("支持协议", DecodeProtocols(v2Protocols));
                    // 这几个位是驱动对「这条连接」的报告，实测纯 2.0 设备也可能带上「支持超速」，
                    // 所以原样列出并附上原始值，不替驱动做判断。
                    port.Add("V2 连接标志", string.Format("0x{0:X}（{1}）", v2Flags, DecodeV2Flags(v2Flags)));
                }

                port.Add("VID:PID", string.Format("{0:x4}:{1:x4}", idVendor, idProduct));
                port.Add("设备描述符", string.Format(
                    "bcdUSB {0:x2}.{1:x2}，类别 0x{2:X2} {3}，子类 0x{4:X2}，协议 0x{5:X2}",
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
                    port.Add("字符串描述符", "读不到语言 ID");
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
            cfgNode.Add("属性", string.Format("0x{0:X2}（{1}{2}）", attr,
                (attr & 0x40) != 0 ? "自供电 " : "总线供电 ",
                (attr & 0x20) != 0 ? "远程唤醒" : "无远程唤醒"));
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
            port.Add("BOS", string.Format("总长度 {0}，能力数 {1}", total, numCaps));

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
                    string.Format("{0}（类型 0x{1:X2}，长度 {2}，数据 {3}）",
                        BosCapName(capType), capType, len, raw));

                if (capType == 0x02 && len >= 4)
                {
                    // USB 2.0 扩展：bmAttributes 的 bit1 = LPM
                    int attr = bos[off + 3];
                    port.Add("  LPM 支持", (attr & 0x02) != 0 ? "是" : "否");
                }
                else if (capType == 0x03 && len >= 8)
                {
                    // SuperSpeed USB：bSSCapabilities / bU1DevExitLat / wU2DevExitLat / bLinkPowerBudget
                    int ssCap = bos[off + 3];
                    int u1 = bos[off + 4];
                    int u2 = bos[off + 5] | (bos[off + 6] << 8);
                    int budget = bos[off + 7];
                    port.Add("  bSSCapabilities", string.Format("0x{0:X2}（LTM {1}，U1 {2}，U2 {3}）",
                        ssCap, (ssCap & 0x01) != 0 ? "支持" : "不支持",
                        (ssCap & 0x02) != 0 ? "支持" : "不支持",
                        (ssCap & 0x04) != 0 ? "支持" : "不支持"));
                    port.Add("  U1 退出延迟", u1 <= 0x0A ? "小于 10 µs" : (u1 - 0x0A) + " µs");
                    port.Add("  U2 退出延迟", u2 <= 0x07FF ? "小于 2048 µs" : (u2 - 0x0800) + " µs");
                    port.Add("  链路功率预算", "0x" + budget.ToString("X2"));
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
            if ((props & 0x1) != 0) parts.Add("用户可插拔");
            if ((props & 0x2) != 0) parts.Add("可调试");
            if ((props & 0x4) != 0) parts.Add("多个伴随端口");
            if ((props & 0x8) != 0) parts.Add("Type-C");
            if (parts.Count == 0) return "";
            return string.Join("，", parts.ToArray());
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
            string type = tt == 0 ? "控制" : tt == 1 ? "同步" : tt == 2 ? "批量" : "中断";
            string s = string.Format("{0} {1}，最大包 {2}，间隔 {3}", dir, type, maxPacket & 0x7FF, interval);
            if (tt == 1)
                s += string.Format("（同步类型 {0}）", (attr >> 2) & 0x03);
            if ((maxPacket & 0x1800) != 0)
                s += string.Format("（高带宽 x{0}）", ((maxPacket >> 11) & 0x03) + 1);
            return s;
        }

        private static string DecodeHubCharacteristics(int v)
        {
            List<string> parts = new List<string>();
            int lpsm = v & 0x03;
            parts.Add(lpsm == 0 ? "整体开关电源" : lpsm == 1 ? "逐端口开关电源" : "电源开关模式 " + lpsm);
            if ((v & 0x04) != 0) parts.Add("复合设备");
            int ocp = (v >> 3) & 0x03;
            parts.Add(ocp == 0 ? "整体过流保护" : ocp == 1 ? "逐端口过流保护" : "过流保护模式 " + ocp);
            int tt = (v >> 5) & 0x03;
            parts.Add("TT 思考时间 " + (tt == 0 ? "32" : tt == 1 ? "64" : tt == 2 ? "96" : "128") + " 位");
            if ((v & 0x80) != 0) parts.Add("端口指示灯");
            return string.Join("，", parts.ToArray());
        }

        private static string DecodeHubCapFlags(uint f)
        {
            List<string> parts = new List<string>();
            if ((f & 0x01) != 0) parts.Add("支持高速");
            if ((f & 0x02) != 0) parts.Add("当前高速");
            if ((f & 0x04) != 0) parts.Add("支持多 TT");
            if ((f & 0x08) != 0) parts.Add("当前多 TT");
            if ((f & 0x10) != 0) parts.Add("根 hub");
            if ((f & 0x20) != 0) parts.Add("连接时可唤醒");
            if ((f & 0x40) != 0) parts.Add("总线供电");
            return parts.Count == 0 ? "无" : string.Join("，", parts.ToArray());
        }

        private static string DecodeProtocols(uint p)
        {
            List<string> parts = new List<string>();
            if ((p & 0x1) != 0) parts.Add("USB 1.1");
            if ((p & 0x2) != 0) parts.Add("USB 2.0");
            if ((p & 0x4) != 0) parts.Add("USB 3.0");
            return parts.Count == 0 ? "无" : string.Join("，", parts.ToArray());
        }

        private static string DecodeV2Flags(uint f)
        {
            List<string> parts = new List<string>();
            if ((f & 0x01) != 0) parts.Add("当前以 SuperSpeed 或更高运行");
            if ((f & 0x02) != 0) parts.Add("支持 SuperSpeed 或更高");
            if ((f & 0x04) != 0) parts.Add("当前以 SuperSpeedPlus 或更高运行");
            if ((f & 0x08) != 0) parts.Add("支持 SuperSpeedPlus 或更高");
            return parts.Count == 0 ? "无" : string.Join("，", parts.ToArray());
        }

        private static string HubTypeName(uint t)
        {
            switch (t)
            {
                case 1: return "根 hub";
                case 2: return "USB 2.0 hub";
                case 3: return "USB 3.0 hub";
                default: return "0x" + t.ToString("X");
            }
        }

        private static string SpeedName(int s)
        {
            switch (s)
            {
                case 0: return "低速 1.5 Mbps";
                case 1: return "全速 12 Mbps";
                case 2: return "高速 480 Mbps";
                case 3: return "超速 5 Gbps";
                case 4: return "超速+ 10 Gbps";
                default: return "未知 (" + s + ")";
            }
        }

        private static string ConnectionStatusName(uint s)
        {
            switch (s)
            {
                case 0: return "未连接设备";
                case 1: return "已连接设备";
                case 2: return "枚举失败";
                case 3: return "一般故障";
                case 4: return "过流";
                case 5: return "供电不足";
                case 6: return "带宽不足";
                case 7: return "hub 嵌套过深";
                case 8: return "接在旧式 hub 上";
                case 9: return "正在枚举";
                case 10: return "正在复位";
                default: return "状态 " + s;
            }
        }

        // bDevCapabilityType：0x02/0x03/0x04 来自 USB 2.0/3.0 规范第 9 章；
        // 0x05 = Platform、0x0A = SuperSpeedPlus（与 libusb / libusbK 的枚举一致）。
        // 其余取值没有查证，一律标成未知并保留原始字节。
        private static string BosCapName(int t)
        {
            switch (t)
            {
                case 0x01: return "Wireless USB";
                case 0x02: return "USB 2.0 扩展";
                case 0x03: return "SuperSpeed USB";
                case 0x04: return "Container ID";
                case 0x05: return "Platform";
                case 0x0A: return "SuperSpeedPlus";
                default: return "未知能力";
            }
        }

        // 常见的平台能力 UUID（只认这几个，其余原样显示）
        private static string PlatformName(byte[] uuid)
        {
            Guid g = new Guid(uuid);
            if (g == new Guid("d8dd60df-4589-4cc7-9cd2-659d9e648a9f")) return "（Microsoft OS 2.0 描述符）";
            if (g == new Guid("23a49675-17d3-4315-96a0-bc4af0b4c1c9")) return "（Intel 平台）";
            return "";
        }

        internal static string UsbClassName(int c)
        {
            switch (c)
            {
                case 0x00: return "（由接口决定）";
                case 0x01: return "音频";
                case 0x02: return "通信";
                case 0x03: return "人机接口";
                case 0x05: return "物理";
                case 0x06: return "图像";
                case 0x07: return "打印机";
                case 0x08: return "大容量存储";
                case 0x09: return "Hub";
                case 0x0A: return "CDC 数据";
                case 0x0B: return "智能卡";
                case 0x0C: return "内容安全";
                case 0x0D: return "视频";
                case 0x0E: return "个人保健";
                case 0x0F: return "音视频";
                case 0x10: return "计费";
                case 0xDC: return "诊断";
                case 0xE0: return "无线控制器";
                case 0xEF: return "杂项";
                case 0xFE: return "应用专用";
                case 0xFF: return "厂商专用";
                default: return "0x" + c.ToString("X2");
            }
        }
    }
}
