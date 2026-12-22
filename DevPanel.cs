using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace SerialAssist
{
    // ------------------------------------------------------------------
    // 设备树节点：显示文本 + 详情（键值对）+ 子节点。
    // 深度扫描要在提权的子进程里跑，结果靠「文本序列化」传回来，所以这里自带读写。
    // ------------------------------------------------------------------
    internal sealed class DevNode
    {
        public string Text = "";
        public List<string[]> Info = new List<string[]>();   // [键, 值]
        public List<DevNode> Children = new List<DevNode>();

        public DevNode() { }

        public DevNode(string text) { Text = text; }

        public void Add(string key, string value)
        {
            if (string.IsNullOrEmpty(value)) return;
            Info.Add(new string[] { key, value });
        }

        private static string Clean(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            return s.Replace("\t", " ").Replace("\r", " ").Replace("\n", " ").Trim();
        }

        // 行格式：
        //   N <TAB> 深度 <TAB> 显示文本
        //   I <TAB> 键 <TAB> 值
        public void Write(StringBuilder sb, int depth)
        {
            sb.Append("N\t").Append(depth).Append('\t').Append(Clean(Text)).Append('\n');
            foreach (string[] kv in Info)
                sb.Append("I\t").Append(Clean(kv[0])).Append('\t').Append(Clean(kv[1])).Append('\n');
            foreach (DevNode c in Children) c.Write(sb, depth + 1);
        }

        public static string Serialize(List<DevNode> roots)
        {
            StringBuilder sb = new StringBuilder();
            foreach (DevNode n in roots) n.Write(sb, 0);
            return sb.ToString();
        }

        public static List<DevNode> Parse(string text)
        {
            List<DevNode> roots = new List<DevNode>();
            if (string.IsNullOrEmpty(text)) return roots;
            List<DevNode> stack = new List<DevNode>();   // stack[i] = 深度 i 的节点
            foreach (string raw in text.Split('\n'))
            {
                string line = raw.TrimEnd('\r');
                if (line.Length < 2 || line[1] != '\t') continue;
                string rest = line.Substring(2);
                if (line[0] == 'N')
                {
                    int depth = 0;
                    string txt = rest;
                    int tab = rest.IndexOf('\t');
                    if (tab > 0 && int.TryParse(rest.Substring(0, tab), out depth))
                        txt = rest.Substring(tab + 1);
                    else
                        depth = 0;
                    DevNode node = new DevNode(txt);
                    while (stack.Count > depth) stack.RemoveAt(stack.Count - 1);
                    if (depth == 0 || stack.Count == 0) roots.Add(node);
                    else stack[stack.Count - 1].Children.Add(node);
                    stack.Add(node);
                }
                else if (line[0] == 'I')
                {
                    if (stack.Count == 0) continue;
                    int tab = rest.IndexOf('\t');
                    string key = tab >= 0 ? rest.Substring(0, tab) : rest;
                    string val = tab >= 0 ? rest.Substring(tab + 1) : "";
                    stack[stack.Count - 1].Add(key, val);
                }
            }
            return roots;
        }
    }

    // ------------------------------------------------------------------
    // 设备信息面板：上面是树（USB 拓扑 / PCIe 列表），下面是详情
    // ------------------------------------------------------------------
    internal sealed class DevPanel : Panel
    {
        private TreeView _tree;
        private TextBox _detail;
        private Button _btnRefresh;
        private Button _btnDeep;
        private Button _btnCopy;
        private Label _lblStatus;

        private int _detailLineH = 16;
        private int _detailLines = 1;                    // 详情当前有多少行（决定详情框高度）
        private List<DevNode> _all = new List<DevNode>();
        private int _mode;                              // 0 = USB，1 = PCIe
        private bool _deep;                             // 当前数据来自深度扫描

        // 树至少留这么高，详情再长也不能把树挤没
        private const int TreeMinH = 90;

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
        private const int EM_LINESCROLL = 0xB6;
        private const int EM_GETFIRSTVISIBLELINE = 0xCE;

        // 0 = USB 设备信息，1 = PCIe 设备信息（由主窗口那两个按钮切）
        public int Mode
        {
            get { return _mode; }
            set
            {
                if (_mode == value) return;
                _mode = value;
                ApplyMode();
            }
        }

        public DevPanel()
        {
            Dock = DockStyle.Fill;
            BorderStyle = BorderStyle.None;

            _btnRefresh = new Button { Text = "刷新", Location = new Point(4, 2), Size = new Size(58, 26) };
            _btnRefresh.Click += OnRefresh;
            _btnDeep = new Button { Text = "深度扫描", Location = new Point(66, 2), Size = new Size(84, 26) };
            _btnDeep.Click += OnDeepScan;
            _btnCopy = new Button { Text = "复制", Location = new Point(154, 2), Size = new Size(58, 26) };
            _btnCopy.Click += OnCopy;

            _lblStatus = new Label
            {
                Location = new Point(218, 8),
                Size = new Size(120, 18),
                AutoSize = false,
                AutoEllipsis = true,
                Text = ""
            };

            _tree = new TreeView
            {
                Location = new Point(4, 32),
                Size = new Size(300, 200),
                HideSelection = false,
                FullRowSelect = true,
                ShowLines = true,
                ShowPlusMinus = true
            };
            _tree.AfterSelect += OnAfterSelect;

            _detail = new TextBox
            {
                Multiline = true,
                ReadOnly = true,
                // 横向滚动条必须有：详情里有很长的行（硬件 ID、描述符原始字节），
                // 只给纵向滚动条的话长行会被直接截掉，看起来就像被折叠了
                ScrollBars = ScrollBars.Both,
                Location = new Point(4, 240),
                Size = new Size(300, 120),
                WordWrap = false
            };

            Controls.AddRange(new Control[] { _btnRefresh, _btnDeep, _btnCopy, _lblStatus, _tree, _detail });
            LayoutControls();
        }

        private static bool IsPci(DevNode n)
        {
            return n.Text.StartsWith("PCI");
        }

        private void ApplyMode()
        {
            bool pci = _mode == 1;
            UpdateStatus();

            _tree.BeginUpdate();
            try
            {
                _tree.Nodes.Clear();
                foreach (DevNode n in _all)
                    if (IsPci(n) == pci) _tree.Nodes.Add(MakeNode(n));
                _tree.ExpandAll();
            }
            finally
            {
                _tree.EndUpdate();
            }

            ShowDetail(null);
            if (_tree.Nodes.Count == 0) return;

            // 根节点自己没有详情（它只是个分类标题）时，直接选中下面第一个设备
            TreeNode pick = _tree.Nodes[0];
            List<string[]> info = pick.Tag as List<string[]>;
            if ((info == null || info.Count == 0) && pick.Nodes.Count > 0) pick = pick.Nodes[0];
            _tree.SelectedNode = pick;
        }

        // 面板高度跟着外框走（和左侧功能区一样高），所以控件位置要自己算
        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            LayoutControls();
        }

        private void LayoutControls()
        {
            if (_tree == null) return;
            int pad = 4;
            int top = 32;
            int avail = Math.Max(120, ClientSize.Height - top - pad * 3);
            int w = Math.Max(60, ClientSize.Width - pad * 2);
            int hbar = SystemInformation.HorizontalScrollBarHeight;

            // 行高要在挂到窗体之后量：构造时面板还没有父容器，_detail.Font 还是默认字体，
            // 量出来的行高会偏小（14px 而不是实际的 16px）。
            try
            {
                using (Graphics g = _detail.CreateGraphics())
                    _detailLineH = (int)Math.Ceiling(_detail.Font.GetHeight(g));
            }
            catch { }
            if (_detailLineH < 8) _detailLineH = 16;

            // 先把宽度定下来（宽度会影响横向滚动条 / 可视行数）
            _detail.Width = w;

            // 详情高度贴合内容：二分出「刚好能完整显示全部行」的最小高度，不折行、不留空白行。
            // 注意不能直接用 Font.GetHeight 乘行数——TextBox 里实际行高比它大，
            // 算出来的框会矮一截，底部几行被切掉、还多出一条纵向滚动条。
            int minDetail = _detailLineH + 8 + hbar;
            int maxDetail = Math.Max(minDetail, avail - TreeMinH);
            bool allFit;
            int detailH = FitDetailHeight(minDetail, maxDetail, out allFit);

            // 内容放得下时按需去掉滚动条：长行需要横向滚动条；连长行都没有就一条滚动条都不要。
            // （ScrollBars.Both 会把两条都画出来，内容明明放得下也挂一条纵向的，很碍眼。）
            if (!allFit)
            {
                _detail.ScrollBars = ScrollBars.Both;
            }
            else if (LongestLineWidth() <= w - 20)
            {
                _detail.ScrollBars = ScrollBars.None;
                detailH = Math.Max(_detailLineH + 8, detailH - hbar);
            }
            else
            {
                _detail.ScrollBars = ScrollBars.Horizontal;
            }

            int treeH = Math.Max(TreeMinH, avail - detailH);
            _tree.SetBounds(pad, top, w, treeH);
            _detail.SetBounds(pad, top + treeH + pad, w, detailH);
            _lblStatus.Width = Math.Max(40, ClientSize.Width - 218 - pad);
        }

        private int LongestLineWidth()
        {
            int max = 0;
            foreach (string l in _detail.Lines)
            {
                int lw = TextRenderer.MeasureText(l, _detail.Font, new Size(0, 0), TextFormatFlags.NoPadding).Width;
                if (lw > max) max = lw;
            }
            return max;
        }

        // 在 [minDetail, maxDetail] 里找能让全部行完整显示的最小高度；放不下就返回 maxDetail。
        private int FitDetailHeight(int minDetail, int maxDetail, out bool allFit)
        {
            allFit = false;
            if (!_detail.IsHandleCreated || _detail.Lines.Length == 0)
            {
                int hbar = SystemInformation.HorizontalScrollBarHeight;
                allFit = true;
                return Math.Min(maxDetail, Math.Max(minDetail, _detailLines * _detailLineH + 8 + hbar));
            }

            // 量的时候必须两条滚动条都在，否则放不下时滚不动、量出来会误判成「放得下」
            _detail.ScrollBars = ScrollBars.Both;
            _detail.Height = maxDetail;
            if (VisibleLines() < _detail.Lines.Length) return maxDetail;   // 真的放不下，靠滚动条

            allFit = true;
            int lo = minDetail, hi = maxDetail;
            while (lo < hi)
            {
                int mid = (lo + hi) / 2;
                _detail.Height = mid;
                if (VisibleLines() >= _detail.Lines.Length) hi = mid; else lo = mid + 1;
            }
            return lo;
        }

        // 当前高度下能完整显示多少行：先滚到顶，再尽量往下滚，看首行停在哪。
        private int VisibleLines()
        {
            int total = _detail.Lines.Length;
            if (total == 0) return int.MaxValue;
            IntPtr h = _detail.Handle;
            SendMessage(h, EM_LINESCROLL, IntPtr.Zero, (IntPtr)(-100000));
            SendMessage(h, EM_LINESCROLL, IntPtr.Zero, (IntPtr)(total + 16));
            int first = (int)SendMessage(h, EM_GETFIRSTVISIBLELINE, IntPtr.Zero, IntPtr.Zero);
            SendMessage(h, EM_LINESCROLL, IntPtr.Zero, (IntPtr)(-100000));   // 量完滚回顶部
            return total - first;
        }

        public void Reload() { OnRefresh(this, EventArgs.Empty); }

        private void OnRefresh(object sender, EventArgs e)
        {
            try
            {
                string summary;
                List<DevNode> roots = DevEnum.ScanBasic(out summary);
                Fill(roots, summary);
            }
            catch (Exception ex)
            {
                _lblStatus.Text = "扫描失败: " + ex.Message;
            }
        }

        // 深度扫描：先在本进程里直接走 hub IOCTL（Win11 上普通用户就够了），
        // 只有真的被拒绝访问才拉一个提权的子进程重跑，结果靠文本传回来。
        private void OnDeepScan(object sender, EventArgs e)
        {
            _btnDeep.Enabled = false;
            _lblStatus.Text = "深度扫描中…";

            System.Threading.Thread t = new System.Threading.Thread(delegate()
            {
                List<DevNode> roots = null;
                bool denied = false;
                string err = null;
                try { roots = DevEnum.ScanDeep(out denied); }
                catch (Exception ex) { err = ex.Message; }

                List<DevNode> r = roots;
                bool d = denied;
                string er = err;
                try { BeginInvoke((Action)(() => OnDeepDone(r, d, er))); }
                catch { }
            });
            t.IsBackground = true;
            t.Start();
        }

        private void OnDeepDone(List<DevNode> roots, bool denied, string err)
        {
            if (err != null)
            {
                _btnDeep.Enabled = true;
                _lblStatus.Text = "扫描失败: " + err;
                return;
            }
            if (roots != null && !denied)
            {
                _btnDeep.Enabled = true;
                Fill(roots, "深度扫描完成");
                return;
            }
            RunElevated();
        }

        // 进程内被拒绝访问：用一个提权的子进程跑，结果写成文本再读回来
        private void RunElevated()
        {
            string outFile = Path.Combine(Path.GetTempPath(), "charlestool_usbdeep.txt");
            try { if (File.Exists(outFile)) File.Delete(outFile); } catch { }

            _lblStatus.Text = "需要管理员权限，正在提权…";

            ProcessStartInfo psi = new ProcessStartInfo(Application.ExecutablePath,
                "--usb-deep-scan \"" + outFile + "\"");
            psi.UseShellExecute = true;   // Verb 只能配合 ShellExecute
            psi.Verb = "runas";
            try
            {
                Process p = Process.Start(psi);
                p.EnableRaisingEvents = true;
                p.Exited += delegate
                {
                    try { BeginInvoke((Action)(() => OnElevatedDone(outFile))); } catch { }
                };
            }
            catch (System.ComponentModel.Win32Exception)
            {
                // 用户在 UAC 弹窗上点了取消（错误码 1223）
                _btnDeep.Enabled = true;
                _lblStatus.Text = "已取消：深度扫描需要管理员权限";
            }
            catch (Exception ex)
            {
                _btnDeep.Enabled = true;
                _lblStatus.Text = "启动失败: " + ex.Message;
            }
        }

        private void OnElevatedDone(string outFile)
        {
            _btnDeep.Enabled = true;
            try
            {
                if (!File.Exists(outFile))
                {
                    _lblStatus.Text = "深度扫描失败（子进程没有输出）";
                    return;
                }
                string text = File.ReadAllText(outFile, Encoding.UTF8);
                List<DevNode> roots = DevNode.Parse(text);
                if (roots.Count == 0)
                {
                    _lblStatus.Text = "深度扫描没有结果";
                    return;
                }
                Fill(roots, "深度扫描完成");
            }
            catch (Exception ex)
            {
                _lblStatus.Text = "读取结果失败: " + ex.Message;
            }
        }

        private void Fill(List<DevNode> roots, string status)
        {
            _all = roots ?? new List<DevNode>();
            _deep = status != null && status.Contains("深度");
            ApplyMode();
        }

        // 汇总只显示当前模式那一类的数量（USB 页只说 USB，PCIe 页只说 PCIe）
        private void UpdateStatus()
        {
            bool pci = _mode == 1;
            int n = 0;
            foreach (DevNode r in _all)
                if (IsPci(r) == pci) n += CountDevices(r);
            string s = pci ? ("PCIe " + n + " 个设备") : ("USB " + n + " 个节点");
            _lblStatus.Text = _deep ? ("深度 · " + s) : s;
        }

        // 统计根节点下面所有真实设备（占位节点「（没有 USB 设备）」之类不算）
        private static int CountDevices(DevNode n)
        {
            int c = 0;
            foreach (DevNode ch in n.Children)
            {
                if (ch.Text.StartsWith("（")) continue;
                c += 1 + CountDevices(ch);
            }
            return c;
        }

        private static TreeNode MakeNode(DevNode n)
        {
            TreeNode t = new TreeNode(n.Text);
            t.Tag = n.Info;
            foreach (DevNode c in n.Children) t.Nodes.Add(MakeNode(c));
            return t;
        }

        private void OnAfterSelect(object sender, TreeViewEventArgs e)
        {
            ShowDetail(e.Node == null ? null : e.Node.Tag as List<string[]>);
        }

        private void ShowDetail(List<string[]> info)
        {
            // 末尾不留空行（Lines 末尾多一个 "\r\n" 会在框里多出一行空白）
            List<string> lines = new List<string>();
            if (info != null)
            {
                foreach (string[] kv in info)
                    if (kv != null && kv.Length >= 2 && !string.IsNullOrEmpty(kv[1]))
                        lines.Add(kv[0] + ": " + kv[1]);
            }
            _detail.Lines = lines.ToArray();
            _detail.SelectionStart = 0;
            _detail.SelectionLength = 0;

            // 详情框高度跟着内容走
            _detailLines = Math.Max(1, lines.Count);
            LayoutControls();
        }

        private void OnCopy(object sender, EventArgs e)
        {
            string text = _detail.Text;
            if (string.IsNullOrEmpty(text)) return;
            try { Clipboard.SetText(text); } catch { }
        }
    }
}
