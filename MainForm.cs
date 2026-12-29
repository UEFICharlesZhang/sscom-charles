using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Ports;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace SerialAssist
{
    public class MainForm : Form
    {
        // 标题里带版本号，方便同时开多个窗口时区分；发版时记得同步改这里
        public const string APP_VERSION = "1.1.10";

        [DllImport("user32.dll")]
        private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

        private void ScrollToBottom()
        {
            const int WM_VSCROLL = 0x0115;
            const int SB_BOTTOM = 7;
            SendMessage(txtReceive.Handle, WM_VSCROLL, (IntPtr)SB_BOTTOM, IntPtr.Zero);
        }

        private SerialPort _port = new SerialPort();
        private long _rxCount = 0;
        private long _txCount = 0;
        private bool _closing = false;

        private ComboBox cmbPort;
        private ComboBox cmbBaud;
        private ComboBox cmbDataBits;
        private ComboBox cmbStopBits;
        private ComboBox cmbParity;
        private ComboBox cmbFlow;
        private Button btnOpen;
        private Button btnRefresh;
        private CheckBox chkDtr;
        private CheckBox chkRts;

        private ComboBox cmbSshHost;
        private TextBox txtSshUser;
        private TextBox txtSshPort;
        private TextBox txtSshKey;
        private TextBox txtSshPass;
        private Button btnSshKey;
        private Button btnSsh;
        // primary engine: system ssh.exe (native sk-/ProxyJump/config support)
        private System.Diagnostics.Process _sshProc;
        // ssh.exe 的 stdin 直接拿字节流：Process.StandardInput 的 StreamWriter 默认用系统编码
        // （中文 Windows 是 GBK/936），发出去的中文在 UTF-8 服务器上就是乱码
        private Stream _sshIn;
        // fallback engine: SSH.NET (password auth only)
        private Renci.SshNet.SshClient _sshClient;
        private Renci.SshNet.ShellStream _sshShell;
        private readonly System.Threading.ManualResetEvent _authEvent = new System.Threading.ManualResetEvent(false);
        private string _authInput = "";
        private volatile bool _authWaiting = false;
        private volatile bool _authEcho = false;

        private CheckBox chkHexView;
        private CheckBox chkTimeStamp;
        private ComboBox cmbTimeStamp;
        private RichTextBox txtReceive;
        private Button btnClearRx;
        private Button btnSaveRx;
        private CheckBox chkLog;
        private TextBox txtPath;
        private Button btnBrowse;

        // 程序员计算器：嵌在控制区和接收区之间，默认隐藏
        private GroupBox _grpRx;
        private GroupBox _calcBox;   // 和左侧功能区一样的分组框（带标题的外框）
        private CalcPanel _calc;
        private Button btnCalc;
        private const int CalcPanelW = 334;   // 分组框宽：GroupBox 左右各内缩 3 px，内部面板正好 328 = InnerW(312) + 2 * InnerX(8)

        // NES 模拟器：同样嵌在控制区和接收区之间，默认隐藏
        private GroupBox _nesBox;
        private NesPanel _nes;
        private Button btnNes;

        // 设备信息（USB / PCIe）：同样嵌在控制区和接收区之间，默认隐藏
        private GroupBox _devBox;
        private DevPanel _dev;
        private Button btnDevUsb;
        private Button btnDevPci;
        private const int DevPanelW = 366;   // 分组框宽：内部面板左右各留 4 px
        private static readonly Color DevOnColor = Color.FromArgb(205, 232, 255);

        private Stopwatch _stopwatch = new Stopwatch();
        private StreamWriter _logWriter;

        private bool _termEsc = false;
        private bool _termOsc = false;
        private bool _oscStPending = false;
        private StringBuilder _termSeq;
        private bool _cursorAppMode = false;
        private bool _tsPending = true; // timestamp to insert at next line start
        private TermScreen _termScreen = new TermScreen();
        private bool _termDirty = false;
        private System.Windows.Forms.Timer _termTimer;
        // 选区 / 右键菜单开着期间攒下来的 HEX 行
        private readonly System.Collections.Generic.List<string> _pendingHex =
            new System.Collections.Generic.List<string>();

        private ToolStripStatusLabel lblRxCount;
        private ToolStripStatusLabel lblTxCount;
        private ToolStripStatusLabel lblStatus;

        public MainForm()
        {
            try
            {
                using (var s = System.Reflection.Assembly.GetExecutingAssembly().GetManifestResourceStream("SerialAssist.app.ico"))
                {
                    if (s != null)
                    {
                        try { Icon = new Icon(s, new Size(256, 256)); }
                        catch { s.Position = 0; Icon = new Icon(s); }
                    }
                }
            }
            catch { }
            BuildUi();
            LoadPorts();
            LoadSshHosts();

            // 记录日志默认打开（放在 LoadPorts 之后，日志文件名里才带得上真实的串口号）
            chkLog.Checked = true;
            _port.DataReceived += OnDataReceived;
            _port.ErrorReceived += OnErrorReceived;
            _port.PinChanged += OnPinChanged;

            _termTimer = new System.Windows.Forms.Timer();
            _termTimer.Interval = 40;
            _termTimer.Tick += OnTerminalTick;
            _termTimer.Start();

            KeyPreview = true;
            KeyPress += OnTerminalKeyPress;
            KeyDown += OnTerminalKeyDown;
            KeyUp += OnTerminalKeyUp;
        }

        private void BuildUi()
        {
            Text = "Charles 的串口调试小助手 v" + APP_VERSION;
            StartPosition = FormStartPosition.CenterScreen;
            Font = new Font("Microsoft YaHei UI", 9F);

            // receive area sized for a 80 cols x 120 rows terminal (height capped by screen)
            var termFont = new Font(TermScreen.AsciiFontName, TermScreen.AsciiSizePt);
            var m10 = TextRenderer.MeasureText("MMMMMMMMMM", termFont, Size.Empty, TextFormatFlags.NoPadding);
            int charW = Math.Max(1, (int)Math.Ceiling(m10.Width / 10f));
            int lineH = (int)Math.Ceiling(termFont.GetHeight());
            int rxW = 80 * charW + 24;
            int rxH = 50 * lineH + 24;
            int maxClientH = Screen.PrimaryScreen.WorkingArea.Height - 60;
            if (rxH + 156 + 24 > maxClientH) rxH = Math.Max(200, maxClientH - 156 - 24);
            int grpRxH = rxH + 32;

            // 左侧功能区五个组的固定高度加起来比接收区高一点（数据管理会被显示选项压住 6px，
            // 标题被盖掉），所以整体再给一点竖向余量
            const int leftPad = 24;
            ClientSize = new Size(266 + rxW + 20 + 8, 8 + grpRxH + 30 + leftPad);
            MinimumSize = new Size(600, 500);

            // ---- left control panel: 4 functional groups ----
            Panel pnlLeft = new Panel
            {
                Location = new Point(8, 8),
                Size = new Size(250, grpRxH - 8 + leftPad),
                BorderStyle = BorderStyle.FixedSingle,
                Anchor = AnchorStyles.Top | AnchorStyles.Left,
                AutoScroll = true
            };

            int gx = 6;       // group box x
            int gw = 234;     // group box width
            int lx = 10;      // label x inside group
            int cx = 62;      // control x inside group
            int cw = 162;    // control width
            int gy = 6;      // group y

            // ===== group 1: serial port settings =====
            GroupBox gbPort = new GroupBox { Text = "串口设置", Location = new Point(gx, gy), Width = gw };
            int y = 22;
            Label lblPort = new Label { Text = "串口号", AutoSize = true, Location = new Point(lx, y + 7) };
            cmbPort = new ComboBox { Location = new Point(cx, y + 4), Width = 98, DropDownStyle = ComboBoxStyle.DropDownList };
            btnRefresh = new Button { Text = "刷新", Location = new Point(164, y + 3), Width = 60 };
            y += 30;
            Label lblBaud = new Label { Text = "波特率", AutoSize = true, Location = new Point(lx, y + 7) };
            cmbBaud = new ComboBox { Location = new Point(cx, y + 4), Width = cw };
            cmbBaud.Items.AddRange(new object[] { 300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 38400, 56000, 57600, 115200, 128000, 230400, 256000, 460800, 921600, 2000000 });
            cmbBaud.Text = "115200";
            y += 30;
            Label lblData = new Label { Text = "数据位", AutoSize = true, Location = new Point(lx, y + 7) };
            cmbDataBits = new ComboBox { Location = new Point(cx, y + 4), Width = cw, DropDownStyle = ComboBoxStyle.DropDownList };
            cmbDataBits.Items.AddRange(new object[] { 5, 6, 7, 8 });
            cmbDataBits.SelectedIndex = 3;
            y += 30;
            Label lblStop = new Label { Text = "停止位", AutoSize = true, Location = new Point(lx, y + 7) };
            cmbStopBits = new ComboBox { Location = new Point(cx, y + 4), Width = cw, DropDownStyle = ComboBoxStyle.DropDownList };
            cmbStopBits.Items.AddRange(new object[] { "1", "1.5", "2" });
            cmbStopBits.SelectedIndex = 0;
            y += 30;
            Label lblParity = new Label { Text = "校验位", AutoSize = true, Location = new Point(lx, y + 7) };
            cmbParity = new ComboBox { Location = new Point(cx, y + 4), Width = cw, DropDownStyle = ComboBoxStyle.DropDownList };
            cmbParity.Items.AddRange(new object[] { "无", "奇校验", "偶校验", "标记", "空格" });
            cmbParity.SelectedIndex = 0;
            y += 30;
            Label lblFlow = new Label { Text = "流控", AutoSize = true, Location = new Point(lx, y + 7) };
            cmbFlow = new ComboBox { Location = new Point(cx, y + 4), Width = cw, DropDownStyle = ComboBoxStyle.DropDownList };
            cmbFlow.Items.AddRange(new object[] { "无", "硬件", "Xon/Xoff", "硬件+Xon/Xoff" });
            cmbFlow.SelectedIndex = 0;
            y += 30;
            chkDtr = new CheckBox { Text = "DTR", AutoSize = true, Location = new Point(lx, y + 4) };
            chkRts = new CheckBox { Text = "RTS", AutoSize = true, Location = new Point(80, y + 4) };
            chkDtr.CheckedChanged += (s, e) => { if (_port.IsOpen) _port.DtrEnable = chkDtr.Checked; };
            chkRts.CheckedChanged += (s, e) => { if (_port.IsOpen) _port.RtsEnable = chkRts.Checked; };
            y += 28;
            btnOpen = new Button { Text = "打开串口", Location = new Point(cx, y), Width = cw, Height = 30 };
            btnOpen.Click += OnOpenClick;
            gbPort.Height = y + 38;
            gbPort.Controls.AddRange(new Control[]
            {
                lblPort, cmbPort, btnRefresh, lblBaud, cmbBaud, lblData, cmbDataBits, lblStop, cmbStopBits,
                lblParity, cmbParity, lblFlow, cmbFlow, chkDtr, chkRts, btnOpen
            });
            gy = gbPort.Bottom + 6;

            // ===== group: ssh connection =====
            GroupBox gbSsh = new GroupBox { Text = "SSH 连接", Location = new Point(gx, gy), Width = gw };
            y = 20;
            Label lblSshHost = new Label { Text = "地址", AutoSize = true, Location = new Point(lx, y + 7) };
            cmbSshHost = new ComboBox { Location = new Point(cx, y + 4), Width = cw, Font = new Font("Consolas", 9F), DropDownStyle = ComboBoxStyle.DropDown };
            y += 30;
            Label lblSshUser = new Label { Text = "用户", AutoSize = true, Location = new Point(lx, y + 7) };
            txtSshUser = new TextBox { Location = new Point(cx, y + 4), Width = cw, Font = new Font("Consolas", 9F) };
            y += 30;
            Label lblSshPort = new Label { Text = "端口", AutoSize = true, Location = new Point(lx, y + 7) };
            txtSshPort = new TextBox { Location = new Point(cx, y + 4), Width = cw, Text = "22", Font = new Font("Consolas", 9F) };
            y += 30;
            Label lblSshKey = new Label { Text = "密钥", AutoSize = true, Location = new Point(lx, y + 7) };
            txtSshKey = new TextBox { Location = new Point(cx, y + 4), Width = 112, Font = new Font("Consolas", 9F) };
            btnSshKey = new Button { Text = "...", Location = new Point(178, y + 3), Width = 46, Height = 24 };
            btnSshKey.Click += OnSshKeyBrowse;
            y += 30;
            Label lblSshPass = new Label { Text = "密码", AutoSize = true, Location = new Point(lx, y + 7) };
            txtSshPass = new TextBox { Location = new Point(cx, y + 4), Width = cw, Font = new Font("Consolas", 9F) };
            txtSshPass.UseSystemPasswordChar = true;
            y += 30;
            btnSsh = new Button { Text = "连接 SSH", Location = new Point(cx, y), Width = cw, Height = 28 };
            btnSsh.Click += OnSshClick;
            gbSsh.Height = y + 38;
            gbSsh.Controls.AddRange(new Control[] { lblSshHost, cmbSshHost, lblSshUser, txtSshUser, lblSshPort, txtSshPort, lblSshKey, txtSshKey, btnSshKey, lblSshPass, txtSshPass, btnSsh });
            gy = gbSsh.Bottom + 6;

            // ===== group: tools =====
            GroupBox gbTool = new GroupBox { Text = "工具", Location = new Point(gx, gy), Width = gw };
            y = 20;
            btnCalc = new Button { Text = "程序员计算器", Location = new Point(lx, y), Width = 214, Height = 28 };
            btnCalc.Click += OnToggleCalc;
            y += 34;
            btnNes = new Button { Text = "Try it !", Location = new Point(lx, y), Width = 214, Height = 28 };
            btnNes.Click += OnToggleNes;
            y += 34;
            btnDevUsb = new Button { Text = "USB 设备信息", Location = new Point(lx, y), Width = 104, Height = 28, UseVisualStyleBackColor = false };
            btnDevUsb.Click += OnToggleDev;
            btnDevPci = new Button { Text = "PCIe 设备信息", Location = new Point(lx + 110, y), Width = 104, Height = 28, UseVisualStyleBackColor = false };
            btnDevPci.Click += OnToggleDev;
            gbTool.Height = y + 38;
            gbTool.Controls.AddRange(new Control[] { btnCalc, btnNes, btnDevUsb, btnDevPci });
            gy = gbTool.Bottom + 6;

            // ===== group 2: display options =====
            GroupBox gbView = new GroupBox { Text = "显示选项", Location = new Point(gx, gy), Width = gw };
            y = 20;
            chkTimeStamp = new CheckBox { Text = "时间戳", AutoSize = true, Location = new Point(lx, y + 4) };
            cmbTimeStamp = new ComboBox { Location = new Point(86, y + 1), Width = 138, DropDownStyle = ComboBoxStyle.DropDownList };
            cmbTimeStamp.Items.AddRange(new object[] { "绝对时间 [HH:mm:ss.fff]", "高精度 [mm:ss.ffffff]" });
            cmbTimeStamp.SelectedIndex = 0;
            cmbTimeStamp.Enabled = false;
            chkTimeStamp.CheckedChanged += (s, e) => { cmbTimeStamp.Enabled = chkTimeStamp.Checked; };
            y += 28;
            chkHexView = new CheckBox { Text = "HEX显示", AutoSize = true, Location = new Point(lx, y) };
            gbView.Height = y + 28;
            gbView.Controls.AddRange(new Control[] { chkTimeStamp, cmbTimeStamp, chkHexView });
            gy = gbView.Bottom + 6;

            // ===== group 3: data management =====
            GroupBox gbData = new GroupBox { Text = "数据管理", Location = new Point(gx, gy), Width = gw };
            y = 20;
            btnClearRx = new Button { Text = "清空接收", Location = new Point(lx, y), Width = 102, Height = 28 };
            btnClearRx.Click += (s, e) =>
            {
                _termScreen.Clear();
                _termEsc = false;
                _termOsc = false;
                _oscStPending = false;
                _termSeq = null;
                _tsPending = true;
                _termDirty = true;
                txtReceive.Clear();
            };
            btnSaveRx = new Button { Text = "保存数据", Location = new Point(120, y), Width = 102, Height = 28 };
            btnSaveRx.Click += OnSaveRx;
            y += 34;
            chkLog = new CheckBox { Text = "记录日志", AutoSize = true, Location = new Point(lx, y + 4) };
            chkLog.CheckedChanged += OnLogChanged;
            txtPath = new TextBox { Location = new Point(86, y + 1), Width = 84 };
            txtPath.Text = "当前目录";
            txtPath.ReadOnly = true;
            btnBrowse = new Button { Text = "...", Location = new Point(172, y), Width = 50, Height = 24 };
            btnBrowse.Click += OnBrowseClick;
            gbData.Height = y + 32;
            gbData.Controls.AddRange(new Control[] { btnClearRx, btnSaveRx, chkLog, txtPath, btnBrowse });

            // align view + data groups to the bottom of the panel
            int dataY = Math.Max(gbTool.Bottom + 12, pnlLeft.Height - gbData.Height - 10);
            gbData.Location = new Point(gx, dataY);
            int viewY = Math.Max(gbTool.Bottom + 12, dataY - gbView.Height - 10);
            gbView.Location = new Point(gx, viewY);

            pnlLeft.Controls.AddRange(new Control[] { gbPort, gbSsh, gbTool, gbView, gbData });

            // minimum window size: initial layout shows the left panel in full
            MinimumSize = new Size(600, ClientSize.Height + 40); // + title bar & borders

            // ---- right receive panel ----
            _grpRx = new GroupBox
            {
                Text = "接收区",
                Location = new Point(266, 8),
                // 高度和左侧功能区一致（上下边缘都对齐）；终端区本身仍是 80 列 × 50 行，
                // 多出来的那一点高度留在分组框里，不去动 txtReceive（它决定终端行列数）
                Size = new Size(rxW + 20, pnlLeft.Height),
                Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Bottom | AnchorStyles.Right
            };
            txtReceive = new RichTextBox
            {
                ReadOnly = false,
                ScrollBars = RichTextBoxScrollBars.Vertical,
                Location = new Point(10, 22),
                Size = new Size(rxW, rxH),
                Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Bottom | AnchorStyles.Right,
                Font = new Font(TermScreen.AsciiFontName, TermScreen.AsciiSizePt),
                ImeMode = ImeMode.Disable,
                WordWrap = true,
                BorderStyle = BorderStyle.Fixed3D
            };
            txtReceive.ContextMenuStrip = BuildRxContextMenu();
            _grpRx.Controls.Add(txtReceive);

            // ---- status bar ----
            StatusStrip strip = new StatusStrip();
            lblStatus = new ToolStripStatusLabel("串口未打开") { ForeColor = Color.Gray };
            lblRxCount = new ToolStripStatusLabel("接收: 0");
            lblTxCount = new ToolStripStatusLabel("发送: 0");
            strip.Items.AddRange(new ToolStripItem[] { lblStatus, lblRxCount, lblTxCount });

            // ---- 程序员计算器：嵌在控制区和接收区之间，默认隐藏 ----
            // 外框和左侧功能区一样（带标题的 GroupBox），里面是无框的面板。
            // 外框高度和左侧功能区完全一样（同一个上边缘、同一个下边缘），并且只钉在左上角：
            // 窗口怎么变，外框都不会被拉长，里面的元素也就不会散开
            _calcBox = new GroupBox
            {
                Text = "程序员计算器",
                Location = new Point(266, 8),
                Size = new Size(CalcPanelW, pnlLeft.Height),
                Anchor = AnchorStyles.Top | AnchorStyles.Left,
                Visible = false
            };
            _calc = new CalcPanel { Dock = DockStyle.Fill, BorderStyle = BorderStyle.None };
            _calcBox.Controls.Add(_calc);

            // ---- NES 模拟器：同样嵌在控制区和接收区之间，默认隐藏 ----
            // 画面按整数倍放大；左侧功能区够高就用 2 倍，否则退回 1 倍
            int nesScale = (pnlLeft.Height - 20 >= NesPanel.ContentHeight(2)) ? 2 : 1;
            int nesW = 8 + NesPanel.ScreenW * nesScale + 8;
            _nesBox = new GroupBox
            {
                Text = "NES 模拟器",
                Location = new Point(266, 8),
                Size = new Size(nesW, pnlLeft.Height),
                Anchor = AnchorStyles.Top | AnchorStyles.Left,
                Visible = false
            };
            _nes = new NesPanel(nesScale) { Dock = DockStyle.Fill };
            _nesBox.Controls.Add(_nes);

            // ---- 设备信息（USB / PCIe）：同样嵌在控制区和接收区之间，默认隐藏 ----
            _devBox = new GroupBox
            {
                Text = "USB 设备信息",
                Location = new Point(266, 8),
                Size = new Size(DevPanelW, pnlLeft.Height),
                Anchor = AnchorStyles.Top | AnchorStyles.Left,
                Visible = false
            };
            _dev = new DevPanel { Dock = DockStyle.Fill };
            _devBox.Controls.Add(_dev);

            Controls.AddRange(new Control[] { pnlLeft, _calcBox, _nesBox, _devBox, _grpRx, strip });
        }

        // 计算器 / NES 嵌在控制区右边：显示时窗口加宽，接收区整体右移，终端列数不变
        private void OnToggleCalc(object sender, EventArgs e)
        {
            _calcBox.Visible = !_calcBox.Visible;
            btnCalc.Text = _calcBox.Visible ? "隐藏计算器" : "程序员计算器";
            LayoutSidePanels();
            if (_calcBox.Visible) _calc.Focus();
        }

        private void OnToggleNes(object sender, EventArgs e)
        {
            bool show = !_nesBox.Visible;
            _nesBox.Visible = show;
            btnNes.Text = show ? "隐藏 NES" : "Try it !";
            LayoutSidePanels();
            if (show) _nes.Start(); else _nes.Stop();
        }

        // 「USB 设备信息」/「PCIe 设备信息」两个入口：
        // 点哪个就以哪个模式打开面板；再点一次当前那个就收起，切到另一个就换模式（不重新扫描）。
        private void OnToggleDev(object sender, EventArgs e)
        {
            int mode = (sender == btnDevPci) ? 1 : 0;
            bool wasVisible = _devBox.Visible;
            bool show = !(wasVisible && _dev.Mode == mode);

            if (show)
            {
                _dev.Mode = mode;
                _devBox.Text = mode == 1 ? "PCIe 设备信息" : "USB 设备信息";
            }
            _devBox.Visible = show;
            UpdateDevButtons();
            LayoutSidePanels();
            if (show && !wasVisible) _dev.Reload();
        }

        private void UpdateDevButtons()
        {
            // 当前打开的那个用浅蓝底色标出来（文字不变，避免两个按钮挤在一行放不下）
            bool open = _devBox.Visible;
            btnDevUsb.BackColor = (open && _dev.Mode == 0) ? DevOnColor : SystemColors.Control;
            btnDevPci.BackColor = (open && _dev.Mode == 1) ? DevOnColor : SystemColors.Control;
        }

        // 按「功能区 / 计算器 / NES / 设备 / 接收区」的顺序重新排位并调整窗口宽度。
        // 接收区宽度必须保持不变（终端固定 80 列），而且它是 Left|Right 锚定的，
        // 窗口一变宽就会被一起拉宽，所以改完窗口要把宽度改回去。
        private void LayoutSidePanels()
        {
            int rxWidth = _grpRx.Width;
            int x = 266;
            if (_calcBox.Visible) { _calcBox.Left = x; x += CalcPanelW + 8; }
            if (_nesBox.Visible) { _nesBox.Left = x; x += _nesBox.Width + 8; }
            if (_devBox.Visible) { _devBox.Left = x; x += DevPanelW + 8; }

            ClientSize = new Size(x + rxWidth + 8, ClientSize.Height);
            _grpRx.Width = rxWidth;
            _grpRx.Left = x;

            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            if (Right > wa.Right) Left = Math.Max(wa.Left, Left - (Right - wa.Right));
        }

        private bool NesHasFocus()
        {
            return _nesBox != null && _nesBox.Visible && _nes.ContainsFocus;
        }

        private bool CalcHasFocus()
        {
            return _calcBox != null && _calcBox.Visible && _calc.ContainsFocus;
        }

        private bool DevHasFocus()
        {
            return _devBox != null && _devBox.Visible && _dev.ContainsFocus;
        }

        private void LoadPorts()
        {
            string current = cmbPort.SelectedItem as string;
            cmbPort.Items.Clear();
            string[] ports = SerialPort.GetPortNames();
            Array.Sort(ports);
            foreach (string p in ports) cmbPort.Items.Add(p);
            if (current != null && cmbPort.Items.Contains(current)) cmbPort.SelectedItem = current;
            else if (cmbPort.Items.Count > 0) cmbPort.SelectedIndex = 0;
        }

        private void OnOpenClick(object sender, EventArgs e)
        {
            if (_port.IsOpen)
            {
                ClosePort();
                return;
            }
            if (cmbPort.SelectedItem == null)
            {
                MessageBox.Show("请选择串口", "提示", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            if (_sshClient != null || _sshProc != null) DisconnectSsh("已断开 SSH");

            try
            {
                _port.PortName = cmbPort.SelectedItem.ToString();
                _port.BaudRate = int.Parse(cmbBaud.Text);
                _port.DataBits = (int)cmbDataBits.SelectedItem;
                _port.Parity = (Parity)cmbParity.SelectedIndex;
                switch (cmbStopBits.SelectedIndex)
                {
                    case 0: _port.StopBits = StopBits.One; break;
                    case 1: _port.StopBits = StopBits.OnePointFive; break;
                    default: _port.StopBits = StopBits.Two; break;
                }
                switch (cmbFlow.SelectedIndex)
                {
                    case 1: _port.Handshake = Handshake.RequestToSend; break;
                    case 2: _port.Handshake = Handshake.XOnXOff; break;
                    case 3: _port.Handshake = Handshake.RequestToSendXOnXOff; break;
                    default: _port.Handshake = Handshake.None; break;
                }
                // 收发都按 UTF-8：现在的 Linux 控制台 / 多数模块都是 UTF-8。
                // （以前是 GB2312，会把 UTF-8 的「…」解成「鈥?」，还会把 ESC 吞掉，详见 Decode）
                _port.Encoding = Encoding.UTF8;
                _port.ReadBufferSize = 4096;
                _port.WriteBufferSize = 4096;
                _port.ReadTimeout = 500;
                _port.WriteTimeout = 2000;
                _port.Open();
                _port.DtrEnable = chkDtr.Checked;
                _port.RtsEnable = chkRts.Checked;

                _stopwatch.Restart();
                _tsPending = true;
                _rxTail = new byte[0];
                _termEsc = false;
                _termOsc = false;
                _oscStPending = false;
                _termSeq = null;
                _cursorAppMode = false;
                _termScreen.Clear();
                _termDirty = true;

                btnOpen.Text = "关闭串口";
                lblStatus.Text = string.Format("已打开 {0} {1},{2},{3},{4}", _port.PortName, _port.BaudRate,
                    _port.DataBits, _port.Parity, _port.StopBits);
                lblStatus.ForeColor = Color.Green;
                SetConfigEnabled(false);
            }
            catch (Exception ex)
            {
                MessageBox.Show("打开串口失败: " + ex.Message, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void ClosePort()
        {
            StopLogging();
            try { _port.Close(); } catch { }
            _stopwatch.Stop();
            btnOpen.Text = "打开串口";
            lblStatus.Text = "串口未打开";
            lblStatus.ForeColor = Color.Gray;
            SetConfigEnabled(true);
        }

        private void OnSshClick(object sender, EventArgs e)
        {
            if (_sshProc != null || _sshClient != null) { DisconnectSsh("SSH 已断开"); return; }
            if (_port.IsOpen) ClosePort();
            string host = cmbSshHost.Text.Trim();
            string user = txtSshUser.Text.Trim();
            string port = txtSshPort.Text.Trim();
            string key = txtSshKey.Text.Trim();
            string pass = txtSshPass.Text;

            // typed text is a ~/.ssh/config alias? pass it straight to ssh.exe
            bool isAlias = false;
            foreach (var item in cmbSshHost.Items)
            {
                var en = item as SshHostEntry;
                if (en != null && en.Alias == host) { isAlias = true; break; }
            }

            // password auth (explicit host + password, no key): SSH.NET engine
            bool useSshNet = !isAlias && key.Length == 0 && pass.Length > 0 && host.Length > 0 && user.Length > 0;

            if (!isAlias && host.Length == 0)
            {
                MessageBox.Show("请输入地址", "提示", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            if (!isAlias && user.Length == 0)
            {
                MessageBox.Show("请输入用户", "提示", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            if (port.Length == 0) port = "22";
            int portNum;
            if (!int.TryParse(port, out portNum) || portNum <= 0) portNum = 22;
            string dest = user.Length > 0 ? (user + "@" + host + ":" + portNum) : host;

            btnSsh.Text = "连接中...";
            btnSsh.Enabled = false;

            if (useSshNet)
            {
                var t = new System.Threading.Thread(() =>
                {
                    Renci.SshNet.SshClient client = null;
                    try
                    {
                        client = new Renci.SshNet.SshClient(
                            new Renci.SshNet.PasswordConnectionInfo(host, portNum, user, pass));
                        _sshClient = client;
                        _rxTail = new byte[0];
                        _termScreen.Clear();
                        _termEsc = false; _termOsc = false; _oscStPending = false; _termSeq = null; _termDirty = true;
                        client.Connect();
                        _sshShell = client.CreateShellStream("xterm-256color",
                            (uint)TermCols(), (uint)TermRows(), 0, 0, 4096);
                        ReadSshStream(_sshShell);
                        BeginInvoke((Action)(() =>
                        {
                            AppendHostToConfig(host, user, port, key);
                            btnSsh.Text = "断开 SSH";
                            btnSsh.Enabled = true;
                            lblStatus.Text = "SSH: " + dest;
                            lblStatus.ForeColor = Color.Green;
                        }));
                    }
                    catch (Exception ex)
                    {
                        try { if (client != null) client.Dispose(); } catch { }
                        _sshClient = null;
                        _sshShell = null;
                        BeginInvoke((Action)(() =>
                        {
                            btnSsh.Text = "连接 SSH";
                            btnSsh.Enabled = true;
                            lblStatus.Text = "SSH 连接失败";
                            lblStatus.ForeColor = Color.Red;
                            MessageBox.Show("SSH 连接失败: " + ex.Message, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        }));
                    }
                });
                t.IsBackground = true;
                t.Start();
                return;
            }

            // primary engine: system ssh.exe (native sk-/ProxyJump/config/agent support)
            var args = "-tt -o StrictHostKeyChecking=accept-new";
            if (!isAlias)
            {
                if (portNum != 22) args += " -p " + portNum;
                if (key.Length > 0) args += " -i \"" + key + "\"";
                args += " " + user + "@" + host;
            }
            else
            {
                args += " " + host; // alias: let ~/.ssh/config decide everything
            }
            try
            {
                var psi = new System.Diagnostics.ProcessStartInfo
                {
                    FileName = "ssh.exe",
                    Arguments = args,
                    UseShellExecute = false,
                    RedirectStandardInput = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true
                };
                _sshProc = new System.Diagnostics.Process { StartInfo = psi, EnableRaisingEvents = true };
                _sshProc.Exited += (s2, e2) =>
                {
                    try { BeginInvoke((Action)(() => DisconnectSsh("SSH 已断开"))); } catch { }
                };
                _sshProc.Start();
                _sshIn = _sshProc.StandardInput.BaseStream;
                _rxTail = new byte[0];
                _termScreen.Clear();
                _termEsc = false; _termOsc = false; _oscStPending = false; _termSeq = null; _termDirty = true;
                ReadSshStream(_sshProc.StandardOutput.BaseStream);
                ReadSshStream(_sshProc.StandardError.BaseStream);
                btnSsh.Text = "断开 SSH";
                btnSsh.Enabled = true;
                lblStatus.Text = "SSH: " + dest;
                lblStatus.ForeColor = Color.Green;
            }
            catch (Exception ex)
            {
                _sshProc = null;
                _sshIn = null;
                btnSsh.Text = "连接 SSH";
                btnSsh.Enabled = true;
                MessageBox.Show("SSH 连接失败: " + ex.Message, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private ContextMenuStrip BuildRxContextMenu()
        {
            var ctx = new ContextMenuStrip();
            var miCopy = new ToolStripMenuItem("复制", null, (s, e2) =>
            {
                if (txtReceive.SelectionLength > 0) txtReceive.Copy();
            });
            var miPaste = new ToolStripMenuItem("粘贴到终端", null, (s, e2) =>
            {
                string clip = Clipboard.GetText();
                if (clip.Length > 0)
                {
                    SendText(clip);
                    _txCount += clip.Length;
                    lblTxCount.Text = "发送: " + _txCount;
                }
            });
            var miSelectAll = new ToolStripMenuItem("全选", null, (s, e2) =>
            {
                txtReceive.SelectAll();
            });
            miCopy.Enabled = false;
            ctx.Opening += (s, e2) => { miCopy.Enabled = txtReceive.SelectionLength > 0; };
            ctx.Items.AddRange(new ToolStripItem[] { miCopy, miPaste, miSelectAll });
            return ctx;
        }

        private int TermCols()
        {
            using (var g = txtReceive.CreateGraphics())
            {
                var sz = g.MeasureString("MMMMMMMMMM", txtReceive.Font);
                float charW = sz.Width / 10f;
                return Math.Max(40, (int)((txtReceive.ClientSize.Width - SystemInformation.VerticalScrollBarWidth - 8) / charW));
            }
        }

        private int TermRows()
        {
            using (var g = txtReceive.CreateGraphics())
            {
                float lineH = txtReceive.Font.GetHeight(g);
                return Math.Max(10, (int)((txtReceive.ClientSize.Height - 8) / lineH));
            }
        }

        private class SshHostEntry
        {
            public string Alias = "";
            public string HostName = "";
            public string User = "";
            public string Port = "";
            public string Key = "";
            public string ProxyJump = "";
            public override string ToString() { return Alias; }
        }

        private void LoadSshHosts()
        {
            try
            {
                string path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".ssh", "config");
                if (!File.Exists(path)) return;
                var entries = new System.Collections.Generic.List<SshHostEntry>();
                var curBlock = new System.Collections.Generic.List<SshHostEntry>();
                string home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
                foreach (string raw in File.ReadAllLines(path))
                {
                    string line = raw.Trim();
                    if (line.Length == 0 || line.StartsWith("#")) continue;
                    int sp = line.IndexOfAny(new[] { ' ', '\t', '=' });
                    string keyword, value;
                    if (sp < 0) { keyword = line; value = ""; }
                    else { keyword = line.Substring(0, sp); value = line.Substring(sp + 1).Trim(); }
                    keyword = keyword.ToLowerInvariant();
                    if (keyword == "host")
                    {
                        curBlock.Clear();
                        foreach (string alias in value.Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries))
                        {
                            if (alias.IndexOfAny(new[] { '*', '?', '!' }) >= 0) continue;
                            var e = new SshHostEntry { Alias = alias };
                            curBlock.Add(e);
                            entries.Add(e);
                        }
                    }
                    else if (curBlock.Count > 0)
                    {
                        foreach (var e in curBlock)
                        {
                            if (keyword == "hostname") e.HostName = value;
                            else if (keyword == "user") e.User = value;
                            else if (keyword == "port") e.Port = value;
                            else if (keyword == "proxyjump") e.ProxyJump = value;
                            else if (keyword == "identityfile" && e.Key.Length == 0)
                            {
                                e.Key = value.StartsWith("~")
                                    ? Path.Combine(home, value.Substring(1).TrimStart('/', '\\'))
                                    : value;
                            }
                        }
                    }
                }
                cmbSshHost.SelectedIndexChanged -= OnSshHostSelected;
                cmbSshHost.Items.Clear();
                foreach (var e in entries) cmbSshHost.Items.Add(e);
                cmbSshHost.SelectedIndexChanged += OnSshHostSelected;
            }
            catch { }
        }

        private void OnSshHostSelected(object sender, EventArgs e)
        {
            var en = cmbSshHost.SelectedItem as SshHostEntry;
            if (en == null) return;
            cmbSshHost.Text = en.HostName.Length > 0 ? en.HostName : en.Alias;
            txtSshUser.Text = en.User;
            txtSshPort.Text = en.Port.Length > 0 ? en.Port : "22";
            txtSshKey.Text = en.Key;
        }

        private void AppendHostToConfig(string host, string user, string port, string key)
        {
            try
            {
                // already known in config (by alias or hostname)? skip
                foreach (var item in cmbSshHost.Items)
                {
                    var en = item as SshHostEntry;
                    if (en != null && (en.Alias == host || en.HostName == host)) return;
                }
                string path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".ssh", "config");
                var sb = new StringBuilder();
                sb.AppendLine();
                sb.AppendLine("Host " + host);
                sb.AppendLine("  HostName " + host);
                sb.AppendLine("  User " + user);
                if (port.Length > 0 && port != "22") sb.AppendLine("  Port " + port);
                if (key.Length > 0) sb.AppendLine("  IdentityFile " + key);
                File.AppendAllText(path, sb.ToString(), Encoding.UTF8);
                LoadSshHosts();
            }
            catch { }
        }

        private void OnAuthPrompt(object sender, Renci.SshNet.Common.AuthenticationPromptEventArgs e)
        {
            foreach (Renci.SshNet.Common.AuthenticationPrompt p in e.Prompts)
            {
                var prompt = p;
                BeginInvoke((Action)(() =>
                {
                    ProcessTerminal(prompt.Request);
                    _termDirty = true;
                }));
                _authInput = "";
                _authEcho = prompt.IsEchoed;
                _authWaiting = true;
                _authEvent.Reset();
                _authEvent.WaitOne();
                if (_closing) { p.Response = null; return; }
                p.Response = _authInput;
            }
        }

        private void DisconnectSsh(string msg)
        {
            if (_sshProc != null)
            {
                try { _sshProc.Kill(); } catch { }
                try { _sshProc.Dispose(); } catch { }
                _sshProc = null;
                _sshIn = null;
            }
            if (_sshClient != null)
            {
                try { _sshShell.Close(); } catch { }
                _sshShell = null;
                try { _sshClient.Disconnect(); } catch { }
                try { _sshClient.Dispose(); } catch { }
                _sshClient = null;
            }
            btnSsh.Text = "连接 SSH";
            btnSsh.Enabled = true;
            lblStatus.Text = msg;
            lblStatus.ForeColor = Color.Gray;
        }

        private void ReadSshStream(Renci.SshNet.ShellStream s)
        {
            var t = new System.Threading.Thread(() =>
            {
                var buf = new byte[4096];
                try
                {
                    while (_sshClient != null && !_closing)
                    {
                        if (s.DataAvailable)
                        {
                            int n = s.Read(buf, 0, buf.Length);
                            if (n <= 0) break;
                            var captured = new byte[n];
                            Array.Copy(buf, captured, n);
                            _rxCount += n;
                            BeginInvoke((Action)(() =>
                            {
                                try { AppendReceive(captured, captured.Length); } catch { }
                            }));
                        }
                        else System.Threading.Thread.Sleep(30);
                    }
                }
                catch { }
                try { BeginInvoke((Action)(() => DisconnectSsh("SSH 已断开"))); } catch { }
            });
            t.IsBackground = true;
            t.Start();
        }

        private void ReadSshStream(Stream s)
        {
            var buf = new byte[4096];
            try
            {
                s.BeginRead(buf, 0, buf.Length, ar =>
                {
                    try
                    {
                        int n = s.EndRead(ar);
                        if (n > 0 && !_closing && _sshProc != null)
                        {
                            _rxCount += n;
                            var data = new byte[n];
                            Array.Copy(buf, data, n);
                            BeginInvoke((Action)(() =>
                            {
                                try { AppendReceive(data, n); } catch { }
                            }));
                            ReadSshStream(s);
                        }
                        else
                        {
                            try { BeginInvoke((Action)(() => DisconnectSsh("SSH 已断开"))); } catch { }
                        }
                    }
                    catch
                    {
                        try { BeginInvoke((Action)(() => DisconnectSsh("SSH 已断开"))); } catch { }
                    }
                }, null);
            }
            catch
            {
                try { BeginInvoke((Action)(() => DisconnectSsh("SSH 已断开"))); } catch { }
            }
        }

        private void OnSshKeyBrowse(object sender, EventArgs e)
        {
            using (var ofd = new OpenFileDialog())
            {
                ofd.Title = "选择私钥文件";
                ofd.Filter = "所有文件 (*.*)|*.*";
                if (ofd.ShowDialog() == DialogResult.OK)
                {
                    txtSshKey.Text = ofd.FileName;
                }
            }
        }

        private bool CommsOpen
        {
            get { return _port.IsOpen || _sshClient != null || _sshProc != null; }
        }

        private void SendText(string s)
        {
            if (_port.IsOpen) { try { _port.Write(s); } catch { } return; }
            if (_sshIn != null)
            {
                try
                {
                    byte[] b = Encoding.UTF8.GetBytes(s);
                    _sshIn.Write(b, 0, b.Length);
                    _sshIn.Flush();
                }
                catch { }
                return;
            }
            if (_sshShell != null)
            {
                try
                {
                    byte[] b = Encoding.UTF8.GetBytes(s);   // 显式 UTF-8，不依赖 ShellStream 的默认编码
                    _sshShell.Write(b, 0, b.Length);
                    _sshShell.Flush();
                }
                catch { }
                return;
            }
            if (_authWaiting)
            {
                if (s == "\r")
                {
                    _termScreen.LineFeed();
                    _termDirty = true;
                    _authWaiting = false;
                    _authEvent.Set();
                }
                else
                {
                    _authInput += s;
                    if (_authEcho && s.Length > 0) { _termScreen.Put(s[0]); _termDirty = true; }
                }
            }
        }

        private void SendBytes(byte[] data, int len)
        {
            if (_port.IsOpen) { try { _port.Write(data, 0, len); } catch { } return; }
            if (_sshIn != null) { try { _sshIn.Write(data, 0, len); _sshIn.Flush(); } catch { } return; }
            if (_sshShell != null) { try { _sshShell.Write(data, 0, len); _sshShell.Flush(); } catch { } return; }
            if (_authWaiting && data.Length > 0 && data[0] == 8)
            {
                if (_authInput.Length > 0)
                {
                    _authInput = _authInput.Substring(0, _authInput.Length - 1);
                    if (_authEcho) { _termScreen.Backspace(); _termDirty = true; }
                }
            }
        }

        private void SetConfigEnabled(bool enabled)
        {
            cmbPort.Enabled = enabled;
            cmbBaud.Enabled = enabled;
            cmbDataBits.Enabled = enabled;
            cmbStopBits.Enabled = enabled;
            cmbParity.Enabled = enabled;
            cmbFlow.Enabled = enabled;
            btnRefresh.Enabled = enabled;
        }

        private void OnDataReceived(object sender, SerialDataReceivedEventArgs e)
        {
            if (_closing) return;
            try
            {
                int n = _port.BytesToRead;
                if (n <= 0) return;
                byte[] buf = new byte[n];
                int read = _port.Read(buf, 0, n);
                if (read <= 0) return;
                _rxCount += read;
                BeginInvoke((Action)(() => AppendReceive(buf, read)));
            }
            catch { }
        }

        private void AppendReceive(byte[] buf, int length)
        {
            if (chkHexView.Checked)
            {
                var sb = new StringBuilder(GetTimeStampNow());
                for (int i = 0; i < length; i++)
                {
                    if (i > 0) sb.Append(' ');
                    sb.Append(buf[i].ToString("X2"));
                }
                sb.Append("\r\n");
                string line = sb.ToString();
                // 选区 / 右键菜单开着时先攒着，AppendText 会把选区冲掉
                if (HoldReceive()) _pendingHex.Add(line);
                else AppendToReceive(line);
                WriteLog(line);
            }
            else
            {
                string s = Decode(buf, length);
                WriteLog(s);
                ProcessTerminal(s);
                if (HoldReceive())
                {
                    // 网格照常更新，只是不重绘，等选区 / 菜单收起来再补
                    _termDirty = true;
                }
                // small chunks (keystroke echo): render immediately for responsiveness;
                // large streams fall back to the throttled timer
                else if (_renderWatch.ElapsedMilliseconds >= 30)
                {
                    _renderWatch.Restart();
                    RenderTerminal();
                }
                else _termDirty = true;
            }

            lblRxCount.Text = "接收: " + _rxCount;
        }

        private void ProcessTerminal(string s)
        {
            for (int idx = 0; idx < s.Length; idx++)
            {
                char c = s[idx];
                if (_oscStPending)
                {
                    _oscStPending = false;
                    if (c == '\\') continue; // ESC \ (ST) - end of OSC/DCS
                    // not ST: fall through and process char normally
                }

                if (_termEsc)
                {
                    _termSeq.Append(c);
                    if (_termOsc)
                    {
                        // OSC: ESC ] ... terminated by BEL or ESC \ (ST)
                        if (c == '\a')
                        {
                            _termEsc = false; _termOsc = false; _termSeq = null;
                        }
                        else if (c == '\x1b')
                        {
                            _termEsc = false; _termOsc = false; _termSeq = null;
                            _oscStPending = true;
                        }
                        else if (_termSeq.Length > 512)
                        {
                            _termEsc = false; _termOsc = false; _termSeq = null;
                        }
                        continue;
                    }
                    if (_termSeq.Length == 1)
                    {
                        if (c == ']') { _termOsc = true; continue; }
                        continue; // first char: [ ? P etc.
                    }
                    if (_termSeq[0] == '[')
                    {
                        // CSI: terminated by letter or ~
                        if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '~')
                        {
                            HandleAnsi(_termSeq.ToString());
                            _termEsc = false;
                            _termSeq = null;
                        }
                        else if (_termSeq.Length > 64)
                        {
                            _termEsc = false;
                            _termSeq = null;
                        }
                    }
                    else
                    {
                        // two-char escape (ESC 7, ESC 8, ESC M, ESC = ...)
                        _termEsc = false;
                        _termSeq = null;
                    }
                    continue;
                }

                if (c == '\x1b')
                {
                    _termEsc = true;
                    _termOsc = false;
                    _termSeq = new StringBuilder();
                }
                else if (c == '\r')
                {
                    _termScreen.Col = 0;
                }
                else if (c == '\n')
                {
                    _termScreen.LineFeed();
                    _tsPending = true;
                }
                else if (c == '\b' || c == '\x7f')
                {
                    _termScreen.Backspace();
                }
                else if (c == '\t')
                {
                    InsertTimeStamp();
                    for (int i = 0; i < 4; i++) _termScreen.Put(' ');
                }
                else if (c >= ' ')
                {
                    InsertTimeStamp();
                    if (char.IsHighSurrogate(c) && idx + 1 < s.Length && char.IsLowSurrogate(s[idx + 1]))
                    {
                        _termScreen.Put(new string(new char[] { c, s[idx + 1] }));
                        idx++;
                    }
                    else _termScreen.Put(c);
                }
            }
            _termDirty = true;
        }

        private void InsertTimeStamp()
        {
            if (!_tsPending) return;
            _tsPending = false;
            if (!chkTimeStamp.Checked) return;
            string ts = GetTimeStampNow();
            if (ts.Length == 0) return;
            foreach (char t in ts) _termScreen.Put(t);
        }

        private void HandleAnsi(string seq)
        {
            if (seq.StartsWith("[?1h")) { _cursorAppMode = true; return; }
            if (seq.StartsWith("[?1l")) { _cursorAppMode = false; return; }
            _termScreen.HandleAnsi(seq);
        }

        private Stopwatch _renderWatch = Stopwatch.StartNew();

        private void RenderTerminal()
        {
            const int WM_SETREDRAW = 0x000B;
            SendMessage(txtReceive.Handle, WM_SETREDRAW, (IntPtr)0, IntPtr.Zero);
            try
            {
                txtReceive.Rtf = _termScreen.RenderRtf();
                // 整块换 Rtf 会把插入点重置到文档开头（0），ScrollToBottom 只滚视图不动插入点。
                // 于是点一下接收区让它拿到焦点时，richedit 会「把插入点滚进视野」，
                // 视图就一下子跳到最上面。这里把插入点一并放到末尾。
                txtReceive.SelectionStart = txtReceive.TextLength;
                txtReceive.SelectionLength = 0;
                ScrollToBottom();
            }
            finally
            {
                SendMessage(txtReceive.Handle, WM_SETREDRAW, (IntPtr)1, IntPtr.Zero);
                txtReceive.Invalidate();
            }
        }

        private void OnTerminalTick(object sender, EventArgs e)
        {
            if (HoldReceive()) return;

            // 攒下来的 HEX 行
            if (_pendingHex.Count > 0)
            {
                for (int i = 0; i < _pendingHex.Count; i++) AppendToReceive(_pendingHex[i]);
                _pendingHex.Clear();
            }

            if (!_termDirty) return;
            _termDirty = false;
            RenderTerminal();
        }

        // 有选区、或者右键菜单正开着时，接收区先不刷新。
        // 刷新是整块换 Rtf（HEX 模式是 AppendText），会把选区冲掉，菜单也可能被顶掉，
        // 于是右键「复制」和 Ctrl+C 都拿不到文字。选区一消失，下一个 tick 就会把攒下的内容补上。
        private bool HoldReceive()
        {
            if (txtReceive.SelectionLength > 0) return true;
            ContextMenuStrip ctx = txtReceive.ContextMenuStrip;
            return ctx != null && ctx.Visible;
        }

        private bool TerminalKeyActive()
        {
            return CommsOpen && ActiveControl != cmbBaud;
        }

        private void SendKeyChar(char c)
        {
            SendText(c.ToString());
            _txCount += 1;
            lblTxCount.Text = "发送: " + _txCount;
        }

        private void OnTerminalKeyPress(object sender, KeyPressEventArgs e)
        {
            // NES 有焦点时按键归模拟器，不能漏到终端里
            if (NesHasFocus())
            {
                e.Handled = true;
                return;
            }
            // 计算器有焦点时按键归计算器，不能漏到终端里
            if (CalcHasFocus())
            {
                _calc.HandleChar(e.KeyChar);
                e.Handled = true;
                return;
            }
            // 设备面板有焦点时按键归面板（树的首字母定位等），不发到终端
            if (DevHasFocus()) return;
            if (!TerminalKeyActive()) return;
            e.Handled = true;
            char c = e.KeyChar;
            if (c == '\r')
            {
                SendText("\r");
                _txCount += 1;
                lblTxCount.Text = "发送: " + _txCount;
            }
            else if (c >= ' ')
            {
                SendKeyChar(c);
            }
        }

        // Tab 是"对话框键"：WinForms 直接拿它做焦点切换（ProcessDialogKey），
        // 根本不会触发 KeyDown —— KeyPreview 也拦不住，所以必须在 ProcessCmdKey 里处理。
        // 否则在终端里按 Tab 补全，焦点会跑到左侧功能区。
        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            // NES 有焦点时按键归模拟器，Tab 之类正常切换焦点
            if (NesHasFocus())
            {
                return base.ProcessCmdKey(ref msg, keyData);
            }

            // 计算器有焦点时 Tab 正常切换焦点，不发给终端
            if (CalcHasFocus())
            {
                // Ctrl+C / Ctrl+V 归计算器（复制当前显示 / 按当前进制粘贴）
                if (keyData == (Keys.Control | Keys.C)) { _calc.CopyCurrent(); return true; }
                if (keyData == (Keys.Control | Keys.V)) { _calc.PasteCurrent(); return true; }
                return base.ProcessCmdKey(ref msg, keyData);
            }

            // 设备面板有焦点时 Tab 之类正常切换焦点，不发给终端
            if (DevHasFocus())
            {
                return base.ProcessCmdKey(ref msg, keyData);
            }

            if (TerminalKeyActive())
            {
                if (keyData == Keys.Tab)
                {
                    SendBytes(new byte[] { 0x09 }, 1);
                    _txCount += 1;
                    lblTxCount.Text = "发送: " + _txCount;
                    return true;
                }
                if (keyData == (Keys.Tab | Keys.Shift))
                {
                    SendText("\x1b[Z");   // Shift+Tab：反向补全（CBT）
                    _txCount += 3;
                    lblTxCount.Text = "发送: " + _txCount;
                    return true;
                }
            }
            return base.ProcessCmdKey(ref msg, keyData);
        }

        private void OnTerminalKeyDown(object sender, KeyEventArgs e)
        {
            // NES 有焦点时按键归模拟器（手柄），不能漏到终端里
            if (NesHasFocus())
            {
                if (_nes.HandleKey(e.KeyCode, true))
                {
                    e.Handled = true;
                    e.SuppressKeyPress = true;
                }
                return;
            }
            if (CalcHasFocus())
            {
                if (_calc.HandleKey(e.KeyCode))
                {
                    e.Handled = true;
                    e.SuppressKeyPress = true;
                }
                return;
            }
            if (DevHasFocus()) return;

            // Ctrl+A：接收区全选。连接 / 未连接都要能用，所以放在 TerminalKeyActive() 之前。
            // 只在焦点在接收区时接管，焦点在左侧输入框（端口、日志路径…）时保留它们自己的全选。
            // 副作用：^A 不再发给设备（按需求「不提供发 ^A」）。
            // SuppressKeyPress 顺带挡掉 KeyPress 里的 0x01，不会再发到串口。
            if (e.Control && !e.Alt && !e.Shift && e.KeyCode == Keys.A && txtReceive.ContainsFocus)
            {
                e.Handled = true;
                e.SuppressKeyPress = true;
                txtReceive.SelectAll();
                return;
            }

            if (!TerminalKeyActive()) return;

            if (e.KeyCode == Keys.Back)
            {
                e.Handled = true;
                e.SuppressKeyPress = true;
                SendBytes(new byte[] { 0x08 }, 1);
                _txCount += 1;
                lblTxCount.Text = "发送: " + _txCount;
                return;
            }

            // Ctrl+letter -> control character (Ctrl+C=0x03, Ctrl+U=0x15, ...)
            if (e.Control && !e.Alt && !e.Shift && e.KeyCode >= Keys.A && e.KeyCode <= Keys.Z)
            {
                e.Handled = true;
                e.SuppressKeyPress = true;
                if (e.KeyCode == Keys.C && txtReceive.SelectionLength > 0)
                {
                    txtReceive.Copy(); // copy selected text
                    return;
                }
                if (e.KeyCode == Keys.V)
                {
                    string clip = Clipboard.GetText();
                    if (clip.Length > 0)
                    {
                        SendText(clip); // paste into the terminal (send)
                        _txCount += clip.Length;
                        lblTxCount.Text = "发送: " + _txCount;
                    }
                    return;
                }
                SendBytes(new byte[] { (byte)(e.KeyCode - Keys.A + 1) }, 1);
                _txCount += 1;
                lblTxCount.Text = "发送: " + _txCount;
                return;
            }

            // Ctrl+Space -> NUL
            if (e.Control && !e.Alt && !e.Shift && e.KeyCode == Keys.Space)
            {
                e.Handled = true;
                e.SuppressKeyPress = true;
                SendBytes(new byte[] { 0 }, 1);
                _txCount += 1;
                lblTxCount.Text = "发送: " + _txCount;
                return;
            }

            string seq = null;
            switch (e.KeyCode)
            {
                case Keys.Up: seq = _cursorAppMode ? "\x1bOA" : "\x1b[A"; break;
                case Keys.Down: seq = _cursorAppMode ? "\x1bOB" : "\x1b[B"; break;
                case Keys.Right: seq = _cursorAppMode ? "\x1bOC" : "\x1b[C"; break;
                case Keys.Left: seq = _cursorAppMode ? "\x1bOD" : "\x1b[D"; break;
                case Keys.Home: seq = "\x1b[H"; break;
                case Keys.End: seq = "\x1b[F"; break;
                case Keys.Insert: seq = "\x1b[2~"; break;
                case Keys.Delete: seq = "\x1b[3~"; break;
                case Keys.PageUp: seq = "\x1b[5~"; break;
                case Keys.PageDown: seq = "\x1b[6~"; break;
                case Keys.Escape: seq = "\x1b"; break;
                case Keys.Tab: seq = "\t"; break;
                case Keys.F1: seq = FuncKeySeq(1); break;
                case Keys.F2: seq = FuncKeySeq(2); break;
                case Keys.F3: seq = FuncKeySeq(3); break;
                case Keys.F4: seq = FuncKeySeq(4); break;
                case Keys.F5: seq = FuncKeySeq(5); break;
                case Keys.F6: seq = FuncKeySeq(6); break;
                case Keys.F7: seq = FuncKeySeq(7); break;
                case Keys.F8: seq = FuncKeySeq(8); break;
                case Keys.F9: seq = FuncKeySeq(9); break;
                case Keys.F10: seq = FuncKeySeq(10); break;
                case Keys.F11: seq = FuncKeySeq(11); break;
                case Keys.F12: seq = FuncKeySeq(12); break;
            }
            if (seq != null)
            {
                e.Handled = true;
                e.SuppressKeyPress = true;
                SendText(seq);
                _txCount += seq.Length;
                lblTxCount.Text = "发送: " + _txCount;
            }
        }

        private void OnTerminalKeyUp(object sender, KeyEventArgs e)
        {
            if (NesHasFocus())
            {
                _nes.HandleKey(e.KeyCode, false);
                e.Handled = true;
            }
        }

        private string FuncKeySeq(int k)
        {
            if (k >= 1 && k <= 4) return "\x1bO" + "PQRS"[k - 1];  // VT100/ANSI: ESCOP..ESCOS
            int[] nums = { 15, 17, 18, 19, 20, 21, 23, 24 };         // F5..F12
            return "\x1b[" + nums[k - 5] + "~";
        }

        private string Decode(byte[] buf, int length)
        {
            byte[] data = new byte[_rxTail.Length + length];
            Buffer.BlockCopy(_rxTail, 0, data, 0, _rxTail.Length);
            Buffer.BlockCopy(buf, 0, data, _rxTail.Length, length);
            _rxTail = new byte[0];

            StringBuilder sb = new StringBuilder(data.Length);
            int runStart = 0;
            for (int i = 0; i < data.Length; i++)
            {
                byte b = data[i];
                if (b < 0x20 || b == 0x7F)
                {
                    // C0 控制字符（含 ESC）自己成一段，绝不喂给多字节解码器
                    AppendRun(sb, data, runStart, i - runStart, false);
                    sb.Append((char)b);
                    runStart = i + 1;
                }
            }
            AppendRun(sb, data, runStart, data.Length - runStart, true);
            return sb.ToString();
        }

        // 上一个 chunk 末尾没写完的 UTF-8 序列（最多 3 字节），留到下一批接着解
        private byte[] _rxTail = new byte[0];

        private void AppendRun(StringBuilder sb, byte[] data, int off, int len, bool allowTail)
        {
            if (len <= 0) return;
            // 只有整段最后才可能留残缺序列；中间被控制字符打断的残缺序列只能当替换字符
            int tail = allowTail ? IncompleteUtf8Tail(data, off, len) : 0;
            int use = len - tail;
            if (use > 0) sb.Append(Encoding.UTF8.GetString(data, off, use));
            if (tail > 0)
            {
                byte[] t = new byte[tail];
                Buffer.BlockCopy(data, off + use, t, 0, tail);
                _rxTail = t;
            }
        }

        // 末尾是不是「还没写完的 UTF-8 序列」；是就返回它的字节数（1..3），否则 0
        private static int IncompleteUtf8Tail(byte[] d, int off, int len)
        {
            for (int back = 1; back <= 3 && back <= len; back++)
            {
                byte b = d[off + len - back];
                if ((b & 0xC0) == 0x80) continue;   // 续字节，再往前找序列起点
                if (b < 0x80) return 0;             // ASCII，不可能残缺
                int need = (b & 0xE0) == 0xC0 ? 2 : (b & 0xF0) == 0xE0 ? 3 : (b & 0xF8) == 0xF0 ? 4 : 0;
                if (need == 0) return 0;            // 非法首字节，交给替换字符
                return need > back ? back : 0;      // 序列没写完
            }
            return 0;
        }

        private void WriteLog(string text)
        {
            if (_logWriter != null)
            {
                try { _logWriter.Write(text); } catch { }
            }
        }

        private string GetTimeStampNow()
        {
            if (!chkTimeStamp.Checked) return string.Empty;
            switch (cmbTimeStamp.SelectedIndex)
            {
                case 1:
                    {
                        TimeSpan t = _stopwatch.Elapsed;
                        long totalMicros = t.Ticks / 10;
                        long micros = totalMicros % 1000000;
                        long totalSeconds = totalMicros / 1000000;
                        long minutes = totalSeconds / 60;
                        long seconds = totalSeconds % 60;
                        return string.Format("[{0:00}:{1:00}.{2:000000}] ", minutes, seconds, micros);
                    }
                default:
                    return DateTime.Now.ToString("[HH:mm:ss.fff] ");
            }
        }

        private void AppendToReceive(string text)
        {
            txtReceive.AppendText(text);
            ScrollToBottom();
        }

        private void OnErrorReceived(object sender, SerialErrorReceivedEventArgs e)
        {
            BeginInvoke((Action)(() =>
            {
                lblStatus.Text = "串口错误: " + e.EventType;
                lblStatus.ForeColor = Color.Red;
            }));
        }

        private void OnPinChanged(object sender, SerialPinChangedEventArgs e)
        {
            BeginInvoke((Action)(() =>
            {
                if (e.EventType == SerialPinChange.CtsChanged) chkRts.Checked = _port.CtsHolding;
            }));
        }

        private string GetSaveDir()
        {
            string dir = txtPath.Text.Trim();
            if (string.IsNullOrEmpty(dir) || dir == "当前目录")
            {
                return AppDomain.CurrentDomain.BaseDirectory;
            }
            try
            {
                if (!Directory.Exists(dir)) Directory.CreateDirectory(dir);
            }
            catch { }
            return dir;
        }

        private string GetPortNameForFile()
        {
            return _port.IsOpen ? _port.PortName : (cmbPort.SelectedItem != null ? cmbPort.SelectedItem.ToString() : "COM");
        }

        private void OnBrowseClick(object sender, EventArgs e)
        {
            using (var fbd = new FolderBrowserDialog())
            {
                fbd.Description = "选择保存目录";
                if (txtPath.Text != "当前目录" && Directory.Exists(txtPath.Text))
                {
                    fbd.SelectedPath = txtPath.Text;
                }
                if (fbd.ShowDialog() == DialogResult.OK)
                {
                    txtPath.Text = fbd.SelectedPath;
                }
            }
        }

        private void OnSaveRx(object sender, EventArgs e)
        {
            string file = Path.Combine(GetSaveDir(), "receive_" + GetPortNameForFile() + "_" + DateTime.Now.ToString("yyyyMMdd_HHmmss") + ".txt");            try
            {
                File.WriteAllText(file, txtReceive.Text, Encoding.UTF8);
                lblStatus.Text = "已保存: " + file;
                lblStatus.ForeColor = Color.Green;
            }
            catch (Exception ex)
            {
                MessageBox.Show("保存失败: " + ex.Message, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void OnLogChanged(object sender, EventArgs e)
        {
            if (!chkLog.Checked)
            {
                StopLogging();
                return;
            }
            string file = Path.Combine(GetSaveDir(), "log_" + GetPortNameForFile() + "_" + DateTime.Now.ToString("yyyyMMdd_HHmmss") + ".log");
            try
            {
                _logWriter = new StreamWriter(file, true, Encoding.UTF8);
                _logWriter.AutoFlush = true;
                _logWriter.WriteLine("=== 串口日志 " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff") + " ===");
                if (_port.IsOpen)
                {
                    _logWriter.WriteLine("端口: " + _port.PortName + "  波特率: " + _port.BaudRate +
                        "  数据位: " + _port.DataBits + "  停止位: " + _port.StopBits + "  校验: " + _port.Parity);
                }
                lblStatus.Text = "日志记录中: " + file;
                lblStatus.ForeColor = Color.Blue;
            }
            catch (Exception ex)
            {
                MessageBox.Show("创建日志文件失败: " + ex.Message, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
                _logWriter = null;
                chkLog.CheckedChanged -= OnLogChanged;
                chkLog.Checked = false;
                chkLog.CheckedChanged += OnLogChanged;
            }
        }

        private void StopLogging()
        {
            if (_logWriter == null) return;
            try
            {
                _logWriter.WriteLine();
                _logWriter.WriteLine("=== 日志结束 " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff") + " ===");
                _logWriter.Close();
            }
            catch { }
            finally
            {
                _logWriter = null;
            }
            if (chkLog != null && chkLog.Checked)
            {
                chkLog.CheckedChanged -= OnLogChanged;
                chkLog.Checked = false;
                chkLog.CheckedChanged += OnLogChanged;
            }
            if (_port.IsOpen)
            {
                lblStatus.Text = string.Format("已打开 {0} {1},{2},{3},{4}", _port.PortName, _port.BaudRate,
                    _port.DataBits, _port.Parity, _port.StopBits);
                lblStatus.ForeColor = Color.Green;
            }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            _closing = true;
            StopLogging();
            if (_nes != null) _nes.Stop();
            _authWaiting = false;
            _authEvent.Set();
            if (_sshProc != null)
            {
                try { _sshProc.Kill(); } catch { }
                _sshProc = null;
                _sshIn = null;
            }
            if (_sshClient != null)
            {
                try { _sshClient.Disconnect(); } catch { }
                try { _sshClient.Dispose(); } catch { }
                _sshClient = null;
                _sshShell = null;
            }
            if (_port.IsOpen)
            {
                try { _port.Close(); } catch { }
            }
            base.OnFormClosing(e);
        }
    }

    public static class Program
    {
        [STAThread]
        public static void Main(string[] args)
        {
            // 提权的子进程：跑 hub IOCTL 的 USB 深度扫描，把结果写成文本后直接退出，不开窗口
            if (args != null && args.Length >= 2 && args[0] == "--usb-deep-scan")
            {
                try { DevEnum.RunDeepScan(args[1]); } catch { }
                return;
            }

            // load embedded assemblies (Renci.SshNet.dll) from resources
            AppDomain.CurrentDomain.AssemblyResolve += (s, e) =>
            {
                try
                {
                    string name = new System.Reflection.AssemblyName(e.Name).Name + ".dll";
                    var asm = System.Reflection.Assembly.GetExecutingAssembly();
                    using (var stream = asm.GetManifestResourceStream("SerialAssist." + name))
                    {
                        if (stream == null) return null;
                        var bytes = new byte[stream.Length];
                        stream.Read(bytes, 0, bytes.Length);
                        return System.Reflection.Assembly.Load(bytes);
                    }
                }
                catch { return null; }
            };
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }
    }

    // Grid-based terminal screen model (rows x cols + cursor), supports
    // absolute cursor positioning and SGR colors used by UEFI menus.
    public class TermScreen
    {
        private struct Cell { public string S; public int A; }
        private System.Collections.Generic.List<System.Collections.Generic.List<Cell>> rows =
            new System.Collections.Generic.List<System.Collections.Generic.List<Cell>>();
        private System.Collections.Generic.List<Cell> cur;
        public int Row, Col;
        private int attr;
        private const int FG = 0x0F, BG = 0xF0, BOLD = 0x100, REV = 0x200;

        // 终端字体：ASCII 用 Consolas；双宽字符（汉字/全角/emoji）单独用一个中文字体，
        // 字号按实测宽度换算成"1 个全角 = 2 个半角格"，否则网格对不齐
        public static readonly string AsciiFontName = "Consolas";
        public static readonly float AsciiSizePt = 9.5f;
        public static readonly string CjkFontName = PickCjkFont();
        public static readonly int AsciiFs = (int)Math.Round(AsciiSizePt * 2f);
        public static readonly int CjkFs = ComputeCjkFs();

        // emoji 单独用符号字体：系统回退字体的步进不是 2 个 ASCII 格（实测 12.7px vs 15.4px），
        // 一行多个 emoji 后面就会左漂，所以同样按实测宽度换算字号
        public static readonly string EmojiFontName = PickEmojiFont();
        public static readonly int EmojiFs = ComputeEmojiFs();

        private static string PickEmojiFont()
        {
            string[] want = { "Segoe UI Emoji", "Segoe UI Symbol", "Noto Color Emoji" };
            try
            {
                using (var f = new System.Drawing.Text.InstalledFontCollection())
                {
                    var have = new System.Collections.Generic.List<string>();
                    foreach (var fam in f.Families) have.Add(fam.Name);
                    foreach (var w in want) if (have.Contains(w)) return w;
                }
            }
            catch { }
            return null;
        }

        private static bool IsEmojiText(string s)
        {
            if (string.IsNullOrEmpty(s)) return false;
            int cp;
            if (s.Length >= 2 && char.IsHighSurrogate(s[0]) && char.IsLowSurrogate(s[1]))
                cp = char.ConvertToUtf32(s[0], s[1]);
            else cp = s[0];
            return cp >= 0x1F000 && cp <= 0x1FAFF;
        }

        private static int ComputeEmojiFs()
        {
            if (EmojiFontName == null) return AsciiFs;
            try
            {
                string sample = "";
                for (int i = 0; i < 10; i++) sample += "\U0001F600";
                float a = MeasureAdvance(AsciiFontName, AsciiSizePt, "MMMMMMMMMM") / 10f;
                float e = MeasureAdvance(EmojiFontName, AsciiSizePt, sample) / 10f;
                if (a <= 0f || e <= 0f) return AsciiFs;
                float target = 2f * a;
                int guess = (int)Math.Round(AsciiSizePt * target / e * 2f);
                int best = AsciiFs; float bestErr = float.MaxValue;
                for (int fs = Math.Max(4, guess - 3); fs <= guess + 3; fs++)
                {
                    float adv = MeasureAdvance(EmojiFontName, fs / 2f, sample) / 10f;
                    float err = Math.Abs(adv - target);
                    if (err < bestErr) { bestErr = err; best = fs; }
                }
                return best;
            }
            catch { return AsciiFs; }
        }

        private static string PickCjkFont()
        {
            // 顺序：先等宽中文字体，再覆盖简体字最全的，最后才是日韩字体（缺字会回退）
            string[] want = { "NSimSun", "SimSun", "Microsoft YaHei UI", "Noto Sans SC",
                              "MS Gothic", "Malgun Gothic", "Yu Gothic" };
            try
            {
                using (var f = new System.Drawing.Text.InstalledFontCollection())
                {
                    var have = new System.Collections.Generic.List<string>();
                    foreach (var fam in f.Families) have.Add(fam.Name);
                    foreach (var w in want) if (have.Contains(w)) return w;
                }
            }
            catch { }
            return null;
        }

        private static float MeasureAdvance(string family, float sizePt, string sample)
        {
            using (var f = new Font(family, sizePt, FontStyle.Regular, GraphicsUnit.Point))
            {
                return TextRenderer.MeasureText(sample, f, Size.Empty, TextFormatFlags.NoPadding).Width;
            }
        }

        // 让中文字体的全角步进正好等于 2 个 ASCII 格（RTF 的 \fsN 以半磅为单位）
        private static int ComputeCjkFs()
        {
            if (CjkFontName == null) return AsciiFs;
            try
            {
                float a = MeasureAdvance(AsciiFontName, AsciiSizePt, "MMMMMMMMMM") / 10f;
                float c = MeasureAdvance(CjkFontName, AsciiSizePt, "中中中中中中中中中中") / 10f;
                if (a <= 0f || c <= 0f) return AsciiFs;
                float size = AsciiSizePt * (2f * a) / c;
                size = Math.Max(4f, Math.Min(40f, size));
                return (int)Math.Round(size * 2f);
            }
            catch { return AsciiFs; }
        }

        // 屏幕窗口高度：缓冲区只增不减，但 CUP/CUU/CUD 的行号是相对"屏幕"的，
        // 也就是最后 ScreenRows 行；更早的行属于回滚区
        public int ScreenRows = 50;

        private int Base() { return Math.Max(0, rows.Count - ScreenRows); }

        public TermScreen() { Clear(); }

        public void Clear()
        {
            rows.Clear();
            cur = new System.Collections.Generic.List<Cell>();
            rows.Add(cur);
            Row = 0; Col = 0; attr = 0;
        }

        // ED2：只清屏幕窗口，保留回滚区，光标不动（SGR 属性也不动）
        public void ClearScreen()
        {
            int b = Base();
            for (int r = b; r < rows.Count; r++) rows[r].Clear();
            while (rows.Count > Row + 1) rows.RemoveAt(rows.Count - 1);
            EnsureRow();
        }

        private void EnsureRow()
        {
            while (rows.Count <= Row) rows.Add(new System.Collections.Generic.List<Cell>());
            if (rows.Count > 1000)
            {
                rows.RemoveRange(0, 500);
                Row -= 500;
            }
            cur = rows[Row];
        }

        // ---- 调试/自测用：只读访问网格 ----
        public int RowCount { get { return rows.Count; } }
        public int ColCount(int row) { return (row >= 0 && row < rows.Count) ? rows[row].Count : 0; }
        public string CellText(int row, int col)
        {
            if (row < 0 || row >= rows.Count) return null;
            var r = rows[row];
            if (col < 0 || col >= r.Count) return null;
            return r[col].S;
        }

        // ---- 东亚宽度：0 = 零宽/组合字符，1 = 半角，2 = 双宽 ----
        private static bool IsZeroWidth(int cp)
        {
            return (cp >= 0x0300 && cp <= 0x036F)
                || (cp >= 0x0483 && cp <= 0x0489)
                || (cp >= 0x0591 && cp <= 0x05BD)
                || (cp >= 0x0610 && cp <= 0x061A)
                || (cp >= 0x064B && cp <= 0x065F)
                || (cp >= 0x0E31 && cp <= 0x0E3A)
                || (cp >= 0x1AB0 && cp <= 0x1AFF)
                || (cp >= 0x1DC0 && cp <= 0x1DFF)
                || (cp >= 0x20D0 && cp <= 0x20FF)
                || (cp >= 0x200B && cp <= 0x200F)
                || (cp >= 0x202A && cp <= 0x202E)
                || (cp >= 0x2060 && cp <= 0x2064)
                || (cp >= 0x302A && cp <= 0x302D)
                || (cp == 0x3099 || cp == 0x309A)
                || (cp >= 0xFE00 && cp <= 0xFE0F)
                || (cp >= 0xFE20 && cp <= 0xFE2F)
                || cp == 0xFEFF
                || (cp >= 0xE0100 && cp <= 0xE01EF);
        }

        private static bool IsWide(int cp)
        {
            return (cp >= 0x1100 && cp <= 0x115F)
                || (cp >= 0x2E80 && cp <= 0x303E)
                || (cp >= 0x3041 && cp <= 0x33FF)
                || (cp >= 0x3400 && cp <= 0x4DBF)
                || (cp >= 0x4E00 && cp <= 0x9FFF)
                || (cp >= 0xA000 && cp <= 0xA4CF)
                || (cp >= 0xAC00 && cp <= 0xD7A3)
                || (cp >= 0xF900 && cp <= 0xFAFF)
                || (cp >= 0xFE10 && cp <= 0xFE19)
                || (cp >= 0xFE30 && cp <= 0xFE6F)
                || (cp >= 0xFF00 && cp <= 0xFF60)
                || (cp >= 0xFFE0 && cp <= 0xFFE6)
                || (cp >= 0x1F300 && cp <= 0x1F64F)
                || (cp >= 0x1F680 && cp <= 0x1F6FF)
                || (cp >= 0x1F900 && cp <= 0x1F9FF)
                || (cp >= 0x20000 && cp <= 0x2FFFD)
                || (cp >= 0x30000 && cp <= 0x3FFFD);
        }

        private static int CodePointWidth(int cp)
        {
            if (cp < 32 || (cp >= 0x7F && cp < 0xA0)) return 0;
            if (IsZeroWidth(cp)) return 0;
            if (IsWide(cp)) return 2;
            return 1;
        }

        public static int TextWidth(string s)
        {
            if (string.IsNullOrEmpty(s)) return 0;
            if (s.Length >= 2 && char.IsHighSurrogate(s[0]) && char.IsLowSurrogate(s[1]))
                return CodePointWidth(char.ConvertToUtf32(s[0], s[1]));
            return CodePointWidth(s[0]);
        }

        private void SetCell(int col, Cell cell)
        {
            if (col < cur.Count) cur[col] = cell;
            else cur.Add(cell);
        }

        // 覆盖 col 之前，把被切开的双宽字符的另一半补成空格
        private void BreakWide(int col)
        {
            if (col >= cur.Count) return;
            if (cur[col].S == "")
            {
                if (col > 0) { var p = cur[col - 1]; cur[col - 1] = new Cell { S = " ", A = p.A }; }
            }
            else if (col + 1 < cur.Count && cur[col + 1].S == "")
            {
                var n = cur[col + 1];
                cur[col + 1] = new Cell { S = " ", A = n.A };
            }
        }

        // 擦除/截断之后清理孤儿占位格：占位格的前一格必须是双宽字符
        private void FixOrphans()
        {
            for (int i = 0; i < cur.Count; i++)
            {
                if (cur[i].S == "")
                {
                    string prev = i > 0 ? cur[i - 1].S : null;
                    if (string.IsNullOrEmpty(prev) || TextWidth(prev) != 2)
                        cur[i] = new Cell { S = " ", A = cur[i].A };
                }
            }
        }

        public void Put(char c) { Put(c.ToString()); }

        public void Put(string s)
        {
            if (string.IsNullOrEmpty(s)) return;
            EnsureRow();
            int w = TextWidth(s);
            if (w == 0)
            {
                // 组合/零宽字符：附着到前一个真实单元格，不占列
                int i = Math.Min(Col, cur.Count) - 1;
                while (i >= 0 && cur[i].S == "") i--;
                if (i >= 0) { var c0 = cur[i]; cur[i] = new Cell { S = c0.S + s, A = c0.A }; }
                return;
            }
            while (cur.Count < Col) cur.Add(new Cell { S = " ", A = 0 });
            BreakWide(Col);
            if (w == 2)
            {
                BreakWide(Col + 1);
                SetCell(Col, new Cell { S = s, A = attr });
                SetCell(Col + 1, new Cell { S = "", A = attr });
                Col += 2;
            }
            else
            {
                SetCell(Col, new Cell { S = s, A = attr });
                Col += 1;
            }
        }

        public void LineFeed() { Row++; Col = 0; EnsureRow(); }

        public void Backspace()
        {
            EnsureRow();
            if (Col > 0) Col--;
            // 落在双宽字符的后半格：退到前半格，整格擦除
            if (Col < cur.Count && cur[Col].S == "" && Col > 0) Col--;
            if (Col < cur.Count)
            {
                BreakWide(Col);
                cur[Col] = new Cell { S = " ", A = 0 };
            }
        }

        private static int P(string s, int def)
        {
            int v;
            if (int.TryParse(s, out v) && v != 0) return v;
            return def;
        }

        public void HandleAnsi(string seq)
        {
            var m = System.Text.RegularExpressions.Regex.Match(seq, @"^\[([?]*)([\d;]*)([A-Za-z~])");
            if (!m.Success) return;
            if (m.Groups[1].Value == "?") return; // DEC private modes handled by caller
            string[] ps = m.Groups[2].Value.Length == 0 ? new string[0] : m.Groups[2].Value.Split(';');
            char cmd = m.Groups[3].Value[0];

            switch (cmd)
            {
                case 'H':
                    {
                        int hr = ps.Length > 0 ? P(ps[0], 1) : 1;
                        int hc = ps.Length > 1 ? P(ps[1], 1) : 1;
                        if (hr < 1) hr = 1;
                        if (hc < 1) hc = 1;
                        Row = Base() + Math.Min(hr - 1, ScreenRows - 1);
                        Col = hc - 1;
                        EnsureRow();
                        break;
                    }
                case 'f': goto case 'H';   // HVP：与 CUP 同义
                case 'G':
                    {
                        int gc = ps.Length > 0 ? P(ps[0], 1) : 1;
                        if (gc < 1) gc = 1;
                        Col = gc - 1;
                        break;
                    }
                case 'd':
                    {
                        int dr = ps.Length > 0 ? P(ps[0], 1) : 1;
                        if (dr < 1) dr = 1;
                        Row = Base() + Math.Min(dr - 1, ScreenRows - 1);
                        EnsureRow();
                        break;
                    }
                case 'A': Row = Math.Max(Base(), Row - (ps.Length > 0 ? P(ps[0], 1) : 1)); EnsureRow(); break;
                case 'B': Row = Math.Min(Row + (ps.Length > 0 ? P(ps[0], 1) : 1), Base() + ScreenRows - 1); EnsureRow(); break;
                case 'C': Col += (ps.Length > 0 ? P(ps[0], 1) : 1); break;
                case 'D': Col = Math.Max(0, Col - (ps.Length > 0 ? P(ps[0], 1) : 1)); break;
                case 'J':
                    {
                        int j = ps.Length > 0 ? P(ps[0], 0) : 0;
                        if (j == 3) Clear();
                        else if (j == 2) ClearScreen();
                        else if (j == 0)
                        {
                            EnsureRow();
                            BreakWide(Col);
                            if (cur.Count > Col) cur.RemoveRange(Col, cur.Count - Col);
                            while (rows.Count > Row + 1) rows.RemoveAt(rows.Count - 1);
                        }
                        break;
                    }
                case 'K':
                    {
                        int k = ps.Length > 0 ? P(ps[0], 0) : 0;
                        EnsureRow();
                        if (k == 0) { BreakWide(Col); if (cur.Count > Col) cur.RemoveRange(Col, cur.Count - Col); }
                        else if (k == 1) { for (int i = 0; i < Col && i < cur.Count; i++) cur[i] = new Cell { S = " ", A = 0 }; FixOrphans(); }
                        else cur.Clear();
                        break;
                    }
                case 'm':
                    if (ps.Length == 0) ApplySgr(0);
                    else foreach (string pv in ps) ApplySgr(P(pv, 0));
                    break;
            }
        }

        private void ApplySgr(int v)
        {
            if (v == 0) attr = 0;
            else if (v == 1) attr |= BOLD;
            else if (v == 7) attr |= REV;
            else if (v == 27) attr &= ~REV;
            else if (v >= 30 && v <= 37) attr = (attr & ~FG) | (v - 29);
            else if (v >= 40 && v <= 47) attr = (attr & ~BG) | ((v - 39) << 4);
            else if (v == 39) attr &= ~FG;
            else if (v == 49) attr &= ~BG;
            else if (v >= 90 && v <= 97) attr = (attr & ~FG) | (v - 89 + 8);
            else if (v >= 100 && v <= 107) attr = (attr & ~BG) | ((v - 99 + 8) << 4);
        }

        private static int[] RtfColors =
        {
            0x000000, 0xAA0000, 0x00AA00, 0xAA5500, 0x0000AA, 0xAA00AA, 0x00AAAA, 0xAAAAAA,
            0x555555, 0xFF0000, 0x00FF00, 0xFFFF00, 0x0000FF, 0xFF00FF, 0x00FFFF, 0xFFFFFF
        };

        public string RenderRtf()
        {
            var sb = new StringBuilder();
            sb.Append(@"{\rtf1\ansi\deff0{\fonttbl{\f0\fmodern\fcharset0 " + AsciiFontName + @";}");
            if (CjkFontName != null) sb.Append(@"{\f1\fnil\fcharset134 " + CjkFontName + @";}");
            if (EmojiFontName != null) sb.Append(@"{\f2\fnil\fcharset0 " + EmojiFontName + @";}");
            sb.Append("}{\\colortbl ;");
            for (int i = 0; i < 16; i++)
                sb.Append("\\red" + ((RtfColors[i] >> 16) & 0xFF) + "\\green" + ((RtfColors[i] >> 8) & 0xFF) + "\\blue" + (RtfColors[i] & 0xFF) + ";");
            sb.Append("}\\f0\\fs" + AsciiFs + " ");
            int curF = 0, curFs = AsciiFs;

            for (int r = 0; r < rows.Count; r++)
            {
                if (r > 0) sb.Append("\\par ");
                var row = rows[r];
                int i = 0;
                while (i < row.Count)
                {
                    int a = row[i].A;
                    int j = i;
                    while (j < row.Count && row[j].A == a) j++;
                    int fg = a & 0x0F, bg = (a >> 4) & 0x0F;
                    if ((a & BOLD) != 0 && fg > 0) fg += 8;
                    if ((a & REV) != 0)
                    {
                        int t = fg; fg = bg; bg = t;
                        if (bg == 0) bg = 8; // reverse default -> white bg
                    }
                    if (fg > 0) sb.Append("\\cf" + fg + " ");
                    else sb.Append("\\cf0 ");
                    if (bg > 0) sb.Append("\\highlight" + bg + " ");
                    else sb.Append("\\highlight0 ");
                    for (int k = i; k < j; k++)
                    {
                        if (row[k].S == "") continue;      // 双宽字符的占位格
                        bool wide = TextWidth(row[k].S) == 2;
                        int f = 0, fs = AsciiFs;
                        if (EmojiFontName != null && IsEmojiText(row[k].S)) { f = 2; fs = EmojiFs; }
                        else if (wide && CjkFontName != null) { f = 1; fs = CjkFs; }
                        if (f != curF || fs != curFs)
                        {
                            sb.Append("\\f" + f + "\\fs" + fs + " ");
                            curF = f; curFs = fs;
                        }
                        AppendRtfText(sb, row[k].S);
                    }
                    i = j;
                }
            }
            sb.Append("}");
            return sb.ToString();
        }

        private static void AppendRtfText(StringBuilder sb, string s)
        {
            if (string.IsNullOrEmpty(s)) return;   // 双宽字符的占位格：不输出
            foreach (char c in s) AppendRtfChar(sb, c);
        }

        private static void AppendRtfChar(StringBuilder sb, char c)
        {
            if (c == '\\') sb.Append(@"\\");
            else if (c == '{') sb.Append(@"\{");
            else if (c == '}') sb.Append(@"\}");
            else if (c < 128) sb.Append(c);
            else sb.Append("\\u" + (short)c + "?");   // RTF 的 \uN 是有符号 16 位
        }

        public string Render()
        {
            var sb = new StringBuilder();
            for (int r = 0; r < rows.Count; r++)
            {
                if (r > 0) sb.Append("\r\n");
                var row = rows[r];
                int end = row.Count;
                while (end > 0 && row[end - 1].S == " ") end--;
                for (int i = 0; i < end; i++) sb.Append(row[i].S);
            }
            return sb.ToString();
        }
    }
}
