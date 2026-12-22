using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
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
        private Button _btnUsb;
        private Button _btnPci;
        private Button _btnRefresh;
        private Button _btnDeep;
        private Button _btnCopy;
        private Label _lblStatus;

        private int _detailLineH = 16;
        private int _detailLines = 1;                    // 详情当前有多少行（决定详情框高度）
        private List<DevNode> _all = new List<DevNode>();
        private int _mode;                              // 0 = USB，1 = PCIe

        // 树至少留这么高，详情再长也不能把树挤没
        private const int TreeMinH = 60;
        private static readonly Color ModeOnColor = Color.FromArgb(205, 232, 255);

        public DevPanel()
        {
            Dock = DockStyle.Fill;
            BorderStyle = BorderStyle.None;

            // 第一行：USB / PCIe 两个模式按钮 + 状态
            _btnUsb = new Button { Text = "USB", Location = new Point(4, 2), Size = new Size(64, 26), UseVisualStyleBackColor = false };
            _btnUsb.Click += delegate { SetMode(0); };
            _btnPci = new Button { Text = "PCIe", Location = new Point(72, 2), Size = new Size(64, 26), UseVisualStyleBackColor = false };
            _btnPci.Click += delegate { SetMode(1); };

            // 第二行：刷新 / 深度扫描 / 复制
            _btnRefresh = new Button { Text = "刷新", Location = new Point(4, 32), Size = new Size(58, 26) };
            _btnRefresh.Click += OnRefresh;
            _btnDeep = new Button { Text = "深度扫描", Location = new Point(66, 32), Size = new Size(84, 26) };
            _btnDeep.Click += OnDeepScan;
            _btnCopy = new Button { Text = "复制", Location = new Point(154, 32), Size = new Size(58, 26) };
            _btnCopy.Click += OnCopy;

            _lblStatus = new Label
            {
                Location = new Point(144, 8),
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
                ScrollBars = ScrollBars.Vertical,
                Location = new Point(4, 240),
                Size = new Size(300, 120),
                WordWrap = false
            };

            Controls.AddRange(new Control[] { _btnUsb, _btnPci, _btnRefresh, _btnDeep, _btnCopy, _lblStatus, _tree, _detail });
            UpdateModeButtons();
            LayoutControls();
        }

        private void UpdateModeButtons()
        {
            _btnUsb.BackColor = _mode == 0 ? ModeOnColor : SystemColors.Control;
            _btnPci.BackColor = _mode == 1 ? ModeOnColor : SystemColors.Control;
        }

        // USB / PCIe 两个按钮切换显示哪一类设备
        private void SetMode(int mode)
        {
            if (_mode == mode) return;
            _mode = mode;
            ApplyMode();
        }

        private static bool IsPci(DevNode n)
        {
            return n.Text.StartsWith("PCI");
        }

        private void ApplyMode()
        {
            UpdateModeButtons();
            bool pci = _mode == 1;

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
            int top = 62;
            int avail = Math.Max(120, ClientSize.Height - top - pad * 3);

            // 行高要在挂到窗体之后量：构造时面板还没有父容器，_detail.Font 还是默认字体，
            // 量出来的行高会偏小（14px 而不是实际的 16px）。
            try
            {
                using (Graphics g = _detail.CreateGraphics())
                    _detailLineH = (int)Math.Ceiling(_detail.Font.GetHeight(g));
            }
            catch { }
            if (_detailLineH < 8) _detailLineH = 16;

            // 详情高度贴合内容：正好放下当前这么多行，不折行也不留空白行。
            // 内容太长时给树留够最小高度，详情自己出滚动条。
            int detailH = _detailLines * _detailLineH + 8;
            int maxDetail = Math.Max(_detailLineH + 8, avail - TreeMinH);
            if (detailH > maxDetail) detailH = maxDetail;
            if (detailH < 24) detailH = 24;

            int treeH = Math.Max(TreeMinH, avail - detailH);
            int w = Math.Max(60, ClientSize.Width - pad * 2);
            _tree.SetBounds(pad, top, w, treeH);
            _detail.SetBounds(pad, top + treeH + pad, w, detailH);
            _lblStatus.Width = Math.Max(40, ClientSize.Width - 144 - pad);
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
            _lblStatus.Text = status ?? "";
            ApplyMode();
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
