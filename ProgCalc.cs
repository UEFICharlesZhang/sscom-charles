using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.Text;
using System.Windows.Forms;

namespace SerialAssist
{
    // 程序员计算器内核（参考 Windows 计算器的程序员页）。
    // 数值按当前位宽存成无符号整数；DEC 显示按位宽做二补码有符号解释。
    // 与 Linux 版 serial_tool.py 里的 ProgCalc 行为一致（用 calc_script.txt 逐条比对）。
    public class ProgCalc
    {
        public const string Digits = "0123456789ABCDEF";

        public static readonly int[] Widths = { 64, 32, 16, 8 };
        public static readonly int[] Radixes = { 16, 10, 8, 2 };
        public static readonly string[] ShiftModes = { "arith", "logical", "rotate", "rotate_carry" };

        public int Width = 64;
        public int Radix = 10;
        public string ShiftMode = "arith";
        public ulong Carry = 0;

        public ulong Value = 0;
        public bool Typing = false;
        public string Pending = null;
        public ulong Left = 0;
        public string Expr = "";
        public string Error = null;

        public static string OpText(string op)
        {
            switch (op)
            {
                case "+": return "+";
                case "-": return "-";
                case "*": return "×";
                case "/": return "÷";
                case "%": return "%";
                case "and": return "AND";
                case "or": return "OR";
                case "xor": return "XOR";
                case "nand": return "NAND";
                case "nor": return "NOR";
                case "lsh": return "<<";
                case "rsh": return ">>";
            }
            return op;
        }

        public static bool IsBinaryOp(string op)
        {
            return op == "+" || op == "-" || op == "*" || op == "/" || op == "%" ||
                   op == "and" || op == "or" || op == "xor" || op == "nand" || op == "nor" ||
                   op == "lsh" || op == "rsh";
        }

        public ulong Mask
        {
            get { return Width >= 64 ? ulong.MaxValue : ((1UL << Width) - 1UL); }
        }

        // ---------------------------------------------------------- 基础
        public void ClearAll()
        {
            Value = 0;
            Typing = false;
            Pending = null;
            Left = 0;
            Expr = "";
            Error = null;
        }

        public void ClearEntry()
        {
            Error = null;
            Value = 0;
            Typing = true;
        }

        private void Fail(string msg)
        {
            Error = msg;
            Pending = null;
            Left = 0;
            Typing = false;
            Expr = "";
        }

        // ---------------------------------------------------------- 输入
        public int DigitValue(char ch)
        {
            char u = char.ToUpperInvariant(ch);
            int d = Digits.IndexOf(u);
            if (d < 0 || d >= Radix) return -1;
            return d;
        }

        public bool InputDigit(char ch)
        {
            if (Error != null) ClearAll();
            int d = DigitValue(ch);
            if (d < 0) return false;
            if (!Typing)
            {
                Value = 0;
                Typing = true;
            }
            ulong m = Mask;
            ulong ud = (ulong)d;
            // Value * Radix + d > m 时拒绝（溢出），和 Windows 计算器一样
            if (Value > (m - ud) / (ulong)Radix) return false;
            Value = Value * (ulong)Radix + ud;
            return true;
        }

        public void Backspace()
        {
            if (Error != null) { ClearAll(); return; }
            if (!Typing) return;
            Value = (Value / (ulong)Radix) & Mask;
        }

        // ---------------------------------------------------------- 粘贴
        // 把文本按指定进制解析成数值，替换当前输入。
        // 非法字符、非十进制的正负号、超出当前位宽时**整体拒绝**，状态不变。
        public bool Paste(string text, int radix)
        {
            if (text == null) return false;
            bool okRadix = false;
            foreach (int x in Radixes) if (x == radix) okRadix = true;
            if (!okRadix) return false;

            string s = text.Trim();
            if (s.Length == 0) return false;
            bool neg = false;
            if (s[0] == '+' || s[0] == '-')
            {
                if (radix != 10) return false;      // 正负号只在十进制下有意义
                neg = s[0] == '-';
                s = s.Substring(1);
            }
            if (s.Length == 0) return false;

            ulong m = Mask;
            ulong v = 0;
            for (int i = 0; i < s.Length; i++)
            {
                int d = Digits.IndexOf(char.ToUpperInvariant(s[i]));
                if (d < 0 || d >= radix) return false;
                ulong ud = (ulong)d;
                if (v > (m - ud) / (ulong)radix) return false;   // 溢出整体拒绝
                v = v * (ulong)radix + ud;
            }
            if (neg) v = (0UL - v) & m;

            if (Error != null) ClearAll();
            Value = v & m;
            Typing = false;
            return true;
        }

        // ---------------------------------------------------------- 运算
        public void SetOp(string op)
        {
            if (Error != null) { ClearAll(); return; }
            if (!IsBinaryOp(op)) return;
            if (Pending != null && Typing)
            {
                ulong r;
                if (!Apply(Left, Pending, Value, out r)) return;
                Value = r;
                Left = r;
            }
            else if (Pending == null)
            {
                Left = Value;
            }
            Pending = op;
            Typing = false;
            Expr = FormatIn(Left, Radix) + " " + OpText(op);
        }

        public void PressEquals()
        {
            if (Error != null) return;
            if (Pending == null) return;
            ulong right = Value;
            string expr = FormatIn(Left, Radix) + " " + OpText(Pending) + " " +
                          FormatIn(right, Radix) + " =";
            ulong r;
            if (!Apply(Left, Pending, right, out r)) return;
            Value = r;
            Expr = expr;
            Pending = null;
            Left = 0;
            Typing = false;
        }

        public void Unary(string op)
        {
            if (Error != null) { ClearAll(); return; }
            ulong m = Mask;
            if (op == "not") Value = (~Value) & m;
            else if (op == "neg") Value = (0UL - Value) & m;
            else return;
            Typing = false;
        }

        public void FlipBit(int i)
        {
            if (Error != null) return;
            if (i < 0 || i >= Width) return;
            Value ^= (1UL << i);
        }

        // ---------------------------------------------------------- 模式
        public void SetWidth(int w)
        {
            bool ok = false;
            foreach (int x in Widths) if (x == w) ok = true;
            if (!ok) return;
            Width = w;
            ulong m = Mask;
            Value &= m;
            Left &= m;
            Carry = 0;
        }

        public void SetRadix(int r)
        {
            foreach (int x in Radixes) if (x == r) { Radix = r; return; }
        }

        public void SetShiftMode(string mode)
        {
            foreach (string s in ShiftModes) if (s == mode) { ShiftMode = mode; return; }
        }

        // ---------------------------------------------------------- 内部
        public long Signed(ulong v)
        {
            int w = Width;
            if (w >= 64) return (long)v;
            ulong sign = 1UL << (w - 1);
            if ((v & sign) != 0) return (long)(v - (1UL << w));
            return (long)v;
        }

        private static ulong AbsU(long s)
        {
            return s < 0 ? (0UL - (ulong)s) : (ulong)s;
        }

        private bool Apply(ulong a, string op, ulong b, out ulong result)
        {
            result = 0;
            ulong m = Mask;
            switch (op)
            {
                case "+": result = (a + b) & m; return true;
                case "-": result = (a - b) & m; return true;
                case "*": result = (a * b) & m; return true;
                case "/":
                case "%":
                {
                    long sa = Signed(a), sb = Signed(b);
                    if (sb == 0) { Fail("除数不能为零"); return false; }
                    ulong ua = AbsU(sa), ub = AbsU(sb);
                    ulong q = ua / ub;
                    ulong r = ua % ub;
                    bool negQ = (sa < 0) != (sb < 0);
                    if (op == "/") result = (negQ ? (0UL - q) : q) & m;
                    else result = (sa < 0 ? (0UL - r) : r) & m;
                    return true;
                }
                case "and": result = a & b; return true;
                case "or": result = a | b; return true;
                case "xor": result = a ^ b; return true;
                case "nand": result = (~(a & b)) & m; return true;
                case "nor": result = (~(a | b)) & m; return true;
                case "lsh": result = Shift(a, b, true); return true;
                case "rsh": result = Shift(a, b, false); return true;
            }
            return false;
        }

        private ulong Shift(ulong v, ulong n, bool isLeft)
        {
            int w = Width;
            ulong m = Mask;
            string mode = ShiftMode;
            if (mode == "rotate")
            {
                int k = (int)(n % (ulong)w);
                if (k == 0) return v & m;
                return ((v << k) | (v >> (w - k))) & m;
            }
            if (mode == "rotate_carry")
            {
                ulong carry = Carry;
                ulong x = v;
                ulong steps = n % (ulong)(w + 1);
                for (ulong i = 0; i < steps; i++)
                {
                    ulong nc;
                    if (isLeft)
                    {
                        nc = (x >> (w - 1)) & 1UL;
                        x = ((x << 1) | carry) & m;
                    }
                    else
                    {
                        nc = x & 1UL;
                        x = ((x >> 1) | (carry << (w - 1))) & m;
                    }
                    carry = nc;
                }
                Carry = carry;
                return x;
            }
            if (isLeft)
            {
                if (n >= (ulong)w) return 0;
                return (v << (int)n) & m;
            }
            if (mode == "logical")
            {
                if (n >= (ulong)w) return 0;
                return (v >> (int)n) & m;
            }
            // 算术右移：符号位填充
            long s = Signed(v);
            if (n >= (ulong)w) return s < 0 ? m : 0UL;
            return ((ulong)(s >> (int)n)) & m;
        }

        // ---------------------------------------------------------- 显示
        private static string ToBase(ulong v, int radix)
        {
            if (v == 0) return "0";
            var sb = new StringBuilder();
            while (v > 0)
            {
                int d = (int)(v % (ulong)radix);
                sb.Insert(0, Digits[d]);
                v /= (ulong)radix;
            }
            return sb.ToString();
        }

        public string FormatIn(ulong v, int radix)
        {
            switch (radix)
            {
                case 16: return v.ToString("X", CultureInfo.InvariantCulture);
                case 10: return Signed(v).ToString(CultureInfo.InvariantCulture);
                case 8: return ToBase(v, 8);
                default: return ToBase(v, 2);
            }
        }

        public string Display()
        {
            if (Error != null) return Error;
            return FormatIn(Value, Radix);
        }

        public string RadixText(int radix)
        {
            if (Error != null) return Error;
            return FormatIn(Value, radix);
        }

        // 界面用：把某个进制下的文本拆成两行显示。
        // 64 位二进制有 64 个字符，挤在一行字号太小，所以按高 32 位 / 低 32 位均分成两行
        // （补足到 64 位再均分，保证两行一样长）。其它情况只有第一行有内容。
        // 注意：RadixText / 复制仍然是不带前导零的原文，这里只影响界面排版。
        public string[] RadixLines(int radix)
        {
            string t = RadixText(radix);
            if (radix != 2 || Width != 64 || Error != null)
                return new string[] { t, "" };
            string bin = t.PadLeft(64, '0');
            return new string[] { bin.Substring(0, 32), bin.Substring(32) };
        }
    }

    // 程序员计算器面板（参考 Windows 计算器的程序员页布局）。
    // 结构（自上而下）：
    //   算式 + 主显示 → HEX/DEC/OCT/BIN 四行 → 分隔线
    //   → [操作区，垂直居中] QWORD/DWORD/WORD/BYTE（点击切换）
    //   → 「位运算 ▼」「移位 ▼」两个下拉（原版是带 Flyout 的 OperatorPanelButton）
    //   → 5 列 × 6 行键盘（左列 A-F，右列运算符，"=" 跨 3 列）
    //   → [底部停靠] 分隔线 + 64 位位图。
    // 位图钉在面板最下面，位按钮无边框，组号标在它对应的那一位的正下方。
    // 操作区三栏之间的间距统一（BlockGap），键盘按钮高度随剩余空间伸缩（限制在合理范围内）。
    public class CalcPanel : Panel
    {
        private const int InnerX = 8;
        private const int InnerW = 312;      // 面板宽 = InnerW + 2 * InnerX = 328
        private const int ValX = 46;          // 四进制数值起点（HEX 标签右边）
        private const int KeyGap = 4;
        private const int KeyMinH = 26;
        private const int KeyMaxH = 42;
        private const int KeyInsetX = 0;    // 键盘和上下各区块左右对齐，不再单独内缩
        // 各区块之间的纵向间距：四进制行 → 位宽按钮 → 位运算/移位下拉 → 数字键盘，全部一样
        private const int BlockGap = 8;
        private const int RowH = 30;       // 位宽行 / 位运算行的高度
        private int _natural;              // 面板自然高度（见构造函数）

        private static readonly string[] RadixNames = { "HEX", "DEC", "OCT", "BIN" };
        private static readonly int[] RadixVals = { 16, 10, 8, 2 };
        // 每行最长可能的字符数：HEX 16 位、DEC 有符号 20 位、OCT 22 位、
        // BIN 在 64 位下拆成两行，每行 32 位
        private static readonly int[] RadixMaxChars = { 16, 20, 22, 32 };
        private static readonly string[] WidthNames = { "QWORD", "DWORD", "WORD", "BYTE" };
        private static readonly int[] WidthVals = { 64, 32, 16, 8 };
        private static readonly string[] ShiftNames = { "算术移位", "逻辑移位", "循环移位", "带进位循环移位" };
        private static readonly string[] ShiftVals = { "arith", "logical", "rotate", "rotate_carry" };
        private static readonly string[] BitOps = { "and", "or", "not", "nand", "nor", "xor" };
        private static readonly string[] BitText = { "AND", "OR", "NOT", "NAND", "NOR", "XOR" };

        // 键盘：左列 A-F，右列运算符，最后一行 "=" 跨 3 列
        private static readonly string[,] KeyIds = new string[6, 5]
        {
            { "A", "lsh", "rsh", "clear", "ce" },
            { "B", "7", "8", "9", "/" },
            { "C", "4", "5", "6", "*" },
            { "D", "1", "2", "3", "-" },
            { "E", "neg", "0", "%", "+" },
            { "F", "back", "=", "=", "=" },
        };

        private readonly ProgCalc _c = new ProgCalc();
        private readonly Color _bg;
        private Label _lblExpr, _lblDisp;
        private Font _dispFont;
        private static readonly float[] DispSizes = { 16F, 14F, 12F, 11F, 10F, 9F, 8F, 7F, 6.5F, 6F };
        private readonly Panel[] _radixRow = new Panel[4];
        private readonly Panel[] _radixBar = new Panel[4];
        private readonly Label[] _radixVal = new Label[4];
        private Label _radixVal2;                    // BIN 行的第二行（低 32 位）
        private readonly Button[] _widthBtn = new Button[4];
        private readonly Button[] _bitBtn = new Button[64];
        private readonly Button[] _digitBtn = new Button[16];
        private readonly Button[,] _keyBtn = new Button[6, 5];
        private readonly ToolStripMenuItem[] _shiftItem = new ToolStripMenuItem[4];
        private Button _btnClear, _btnClearEntry;
        private Button _btnBitwise, _btnShift;
        private ContextMenuStrip _menuBitwise, _menuShift, _menuCp;
        private int _cpRadix;                      // 右键菜单当前针对的进制（-1 = 当前进制）
        private Panel _keyHost;

        public CalcPanel()
        {
            SetStyle(ControlStyles.Selectable, true);
            TabStop = true;
            Font = new Font("Microsoft YaHei UI", 9F);
            _bg = BackColor;

            BuildCopyPasteMenu();

            Panel top = new Panel { Dock = DockStyle.Top, BackColor = _bg };
            top.Height = BuildTop(top);

            _keyHost = new Panel { Dock = DockStyle.Fill, BackColor = _bg };
            BuildGroup();
            _keyHost.SizeChanged += delegate(object s, EventArgs e) { LayoutGroup(); };

            Panel bitHost = new Panel { Dock = DockStyle.Bottom, BackColor = _bg };
            bitHost.Height = BuildBits(bitHost);

            // 停靠顺序：先加 Fill 的那个，它最后才拿到剩余空间
            Controls.Add(_keyHost);
            Controls.Add(top);
            Controls.Add(bitHost);

            // 自然高度：上下各留 BlockGap、键盘按钮取最大高度时整个面板刚好放满。
            // 外框比这个高度矮时键盘按钮会缩到最小 26 px，再矮就会裁掉内容
            _natural = top.Height + 2 * BlockGap
                       + (RowH + BlockGap + RowH + BlockGap + 6 * KeyMaxH + 5 * KeyGap)
                       + bitHost.Height;

            UpdateUi();
            LayoutGroup();
        }

        // 面板自然高度（内容按最大键高排布时所需的高度）
        public int NaturalHeight { get { return _natural; } }

        // ---- 顶部：算式 / 主显示 / 四进制 + 一条分隔线 ----
        private int BuildTop(Panel host)
        {
            int y = 8;

            _lblExpr = new Label
            {
                Location = new Point(InnerX, y),
                Size = new Size(InnerW, 16),
                TextAlign = ContentAlignment.MiddleRight,
                ForeColor = Color.Gray
            };
            host.Controls.Add(_lblExpr);
            y += 20;

            _lblDisp = new Label
            {
                Location = new Point(InnerX, y),
                Size = new Size(InnerW, 34),
                TextAlign = ContentAlignment.MiddleRight,
                Font = new Font("Consolas", 16F, FontStyle.Bold)
            };
            host.Controls.Add(_lblDisp);
            _lblDisp.ContextMenuStrip = _menuCp;
            _lblDisp.Tag = -1;                     // -1 = 主显示，按当前进制
            y += 44;

            // 四进制显示（HEX / DEC / OCT / BIN），点哪行就按哪行输入
            // 每行字号按自身最长内容自适应：HEX/DEC/OCT 保持大字号；
            // BIN 在 64 位下有两行（高 32 位 / 低 32 位），每行 32 个字符，字号能放大一倍
            for (int i = 0; i < 4; i++)
            {
                int idx = i;
                bool two = (i == 3);
                int rowH = two ? 48 : 24;
                Font valFont = FitValueFont(InnerW - ValX - 4, RadixMaxChars[i]);
                Panel row = new Panel { Location = new Point(InnerX, y), Size = new Size(InnerW, rowH), BackColor = _bg };
                Panel bar = new Panel
                {
                    Location = new Point(0, 3),
                    Size = new Size(3, rowH - 6),
                    BackColor = Color.FromArgb(0, 120, 212),
                    Visible = false
                };
                Label nm = new Label
                {
                    Text = RadixNames[i],
                    Location = new Point(8, 2),
                    Size = new Size(34, 20),
                    TextAlign = ContentAlignment.MiddleLeft
                };
                Label val = new Label
                {
                    Location = new Point(ValX, 2),
                    Size = new Size(InnerW - ValX, 20),
                    TextAlign = ContentAlignment.MiddleLeft,
                    Font = valFont
                };
                row.Controls.AddRange(new Control[] { bar, nm, val });
                Label val2 = null;
                if (two)
                {
                    val2 = new Label
                    {
                        Location = new Point(ValX, 24),
                        Size = new Size(InnerW - ValX, 20),
                        TextAlign = ContentAlignment.MiddleLeft,
                        Font = valFont
                    };
                    row.Controls.Add(val2);
                    _radixVal2 = val2;
                }
                // 右键：复制 / 粘贴这一行的进制
                List<Control> ctlList = new List<Control>(new Control[] { row, bar, nm, val });
                if (val2 != null) ctlList.Add(val2);
                foreach (Control ctl in ctlList)
                {
                    ctl.ContextMenuStrip = _menuCp;
                    ctl.Tag = RadixVals[i];
                }
                EventHandler pick = delegate(object s, EventArgs e)
                {
                    _c.SetRadix(RadixVals[idx]);
                    UpdateUi();
                    Focus();
                };
                row.Click += pick;
                nm.Click += pick;
                val.Click += pick;
                bar.Click += pick;
                if (val2 != null) val2.Click += pick;
                _radixRow[i] = row;
                _radixBar[i] = bar;
                _radixVal[i] = val;
                host.Controls.Add(row);
                y += rowH;
            }
            y += BlockGap;

            // 四进制下面一条分隔线：上面是显示区，下面是操作区（位宽 / 位运算 / 键盘）
            Panel divider = new Panel
            {
                Location = new Point(InnerX, y),
                Size = new Size(InnerW, 1),
                BackColor = Color.FromArgb(180, 180, 180)
            };
            host.Controls.Add(divider);
            y += 1;

            return y;
        }

        // ---- 操作区：位宽按钮 + 位运算/移位下拉 + 键盘，三栏作为一个整体放在 _keyHost 里 ----
        private void BuildGroup()
        {
            // 位宽：点击切换（和原版的 ProgWordSizeButton 一样）
            for (int i = 0; i < 4; i++)
            {
                int idx = i;
                Button b = new Button
                {
                    Text = WidthNames[i],
                    FlatStyle = FlatStyle.Flat
                };
                b.Click += delegate(object s, EventArgs e)
                {
                    _c.SetWidth(WidthVals[idx]);
                    UpdateUi();
                    Focus();
                };
                _widthBtn[i] = b;
                _keyHost.Controls.Add(b);
            }

            // 位运算 / 移位：原版是两个带 Flyout 的按钮，这里做成下拉菜单
            _btnBitwise = new Button { Text = "位运算 ▼", FlatStyle = FlatStyle.Flat };
            _btnShift = new Button { Text = "移位 ▼", FlatStyle = FlatStyle.Flat };
            BuildMenus();
            _btnBitwise.Click += delegate(object s, EventArgs e)
            {
                _menuBitwise.Show(_btnBitwise, new Point(0, _btnBitwise.Height));
            };
            _btnShift.Click += delegate(object s, EventArgs e)
            {
                _menuShift.Show(_btnShift, new Point(0, _btnShift.Height));
            };
            _keyHost.Controls.Add(_btnBitwise);
            _keyHost.Controls.Add(_btnShift);

            BuildKeys();
        }

        // ---- 复制 / 粘贴：主显示和四进制行都有右键菜单 ----
        private void BuildCopyPasteMenu()
        {
            _menuCp = new ContextMenuStrip { ShowImageMargin = false, Font = Font };
            ToolStripMenuItem miCopy = new ToolStripMenuItem("复制");
            miCopy.Click += delegate(object s, EventArgs e) { CopyText(_cpRadix); };
            ToolStripMenuItem miPaste = new ToolStripMenuItem("粘贴");
            miPaste.Click += delegate(object s, EventArgs e) { PasteText(_cpRadix); };
            _menuCp.Items.Add(miCopy);
            _menuCp.Items.Add(miPaste);
            _menuCp.Opening += delegate(object s, System.ComponentModel.CancelEventArgs e)
            {
                Control src = ((ContextMenuStrip)s).SourceControl;
                int r = (src != null && src.Tag is int) ? (int)src.Tag : -1;
                _cpRadix = (r < 0) ? _c.Radix : r;
            };
            _menuCp.Closed += delegate(object s, ToolStripDropDownClosedEventArgs e) { Focus(); };
        }

        // 复制指定进制下的数值（主显示用当前进制）
        public void CopyText(int radix)
        {
            string t = _c.RadixText(radix);
            if (string.IsNullOrEmpty(t)) return;
            try { Clipboard.SetText(t); }
            catch (Exception) { /* 剪贴板被别的程序占用时忽略 */ }
        }

        // 把剪贴板里的文本按指定进制粘贴进来；解析失败则什么都不做
        public bool PasteText(int radix)
        {
            string t;
            try
            {
                if (!Clipboard.ContainsText()) return false;
                t = Clipboard.GetText();
            }
            catch (Exception) { return false; }
            if (!_c.Paste(t, radix)) return false;
            UpdateUi();
            return true;
        }

        public void CopyCurrent() { CopyText(_c.Radix); }

        public bool PasteCurrent() { return PasteText(_c.Radix); }

        private void BuildMenus()
        {            _menuBitwise = new ContextMenuStrip { ShowImageMargin = false, Font = Font };
            for (int i = 0; i < BitOps.Length; i++)
            {
                string op = BitOps[i];
                ToolStripMenuItem mi = new ToolStripMenuItem(BitText[i]);
                mi.Click += delegate(object s, EventArgs e)
                {
                    if (op == "not") _c.Unary("not"); else _c.SetOp(op);
                    UpdateUi();
                };
                _menuBitwise.Items.Add(mi);
            }
            _menuBitwise.Closed += delegate(object s, ToolStripDropDownClosedEventArgs e) { Focus(); };

            _menuShift = new ContextMenuStrip { ShowImageMargin = false, Font = Font };
            for (int i = 0; i < ShiftNames.Length; i++)
            {
                int idx = i;
                ToolStripMenuItem mi = new ToolStripMenuItem(ShiftNames[i]);
                mi.Click += delegate(object s, EventArgs e)
                {
                    _c.SetShiftMode(ShiftVals[idx]);
                    UpdateUi();
                };
                _menuShift.Items.Add(mi);
                _shiftItem[i] = mi;
            }
            _menuShift.Closed += delegate(object s, ToolStripDropDownClosedEventArgs e) { Focus(); };
        }

        // ---- 键盘：5 列 × 6 行 ----
        private void BuildKeys()
        {
            for (int r = 0; r < 6; r++)
            {
                for (int c = 0; c < 5; c++)
                {
                    string id = KeyIds[r, c];
                    if (id == "=" && c > 2) continue;      // 跨 3 列，只建一个
                    Button b = new Button
                    {
                        FlatStyle = FlatStyle.Flat,
                        Font = new Font("Microsoft YaHei UI", 10F),
                        Text = KeyText(id)
                    };
                    string key = id;
                    b.Click += delegate(object s, EventArgs e)
                    {
                        Press(key);
                        Focus();
                    };
                    int di = ProgCalc.Digits.IndexOf(id);
                    if (id.Length == 1 && di >= 0) _digitBtn[di] = b;
                    if (id == "clear") _btnClear = b;
                    if (id == "ce") _btnClearEntry = b;
                    _keyBtn[r, c] = b;
                    _keyHost.Controls.Add(b);
                }
            }
        }

        // 操作区三栏（位宽 / 位运算 / 键盘）作为一个整体，在分隔线和位图之间的剩余空间里垂直居中；
        // 三栏之间的间距都是 BlockGap，上下也至少留 BlockGap：两条分隔线都不会贴着按钮。
        // 键盘按钮高度随剩余空间伸缩（限制在合理范围内），所以窗口怎么变，元素都不会散开
        private void LayoutGroup()
        {
            int avail = _keyHost.ClientSize.Height;
            int kh = (avail - 4 * BlockGap - 2 * RowH - 5 * KeyGap) / 6;
            if (kh < KeyMinH) kh = KeyMinH;
            if (kh > KeyMaxH) kh = KeyMaxH;
            int keysH = 6 * kh + 5 * KeyGap;
            int groupH = RowH + BlockGap + RowH + BlockGap + keysH;
            int y0 = Math.Max(BlockGap, (avail - groupH) / 2);

            // 位宽按钮行：最后一个按钮吃掉除不尽的余数，整行右边缘正好落在 InnerX + InnerW
            int rowBtnW = (InnerW - 3 * 2) / 4;
            for (int i = 0; i < 4; i++)
            {
                int w = (i == 3) ? InnerW - 3 * (rowBtnW + 2) : rowBtnW;
                _widthBtn[i].SetBounds(InnerX + i * (rowBtnW + 2), y0, w, RowH);
            }

            // 位运算 / 移位下拉
            int y1 = y0 + RowH + BlockGap;
            int halfW = (InnerW - 4) / 2;
            _btnBitwise.SetBounds(InnerX, y1, halfW, RowH);
            _btnShift.SetBounds(InnerX + halfW + 4, y1, InnerW - halfW - 4, RowH);

            // 键盘
            int y2 = y1 + RowH + BlockGap;
            int blockW = InnerW - 2 * KeyInsetX;
            int kw = (blockW - 4 * KeyGap) / 5;
            int rem = blockW - 4 * KeyGap - 5 * kw;   // 余数给最后一列，保证左右严格对称
            int x0 = InnerX + KeyInsetX;
            for (int r = 0; r < 6; r++)
            {
                for (int c = 0; c < 5; c++)
                {
                    Button b = _keyBtn[r, c];
                    if (b == null) continue;
                    int span = (r == 5 && c == 2) ? 3 : 1;
                    int w = span * kw + (span - 1) * KeyGap;
                    if (c + span == 5) w += rem;
                    b.SetBounds(x0 + c * (kw + KeyGap), y2 + r * (kh + KeyGap), w, kh);
                }
            }
        }

        // ---- 底部停靠：分隔线 + 64 位位图（4 行 × 16 位，按半字节分组）----
        // 位按钮无边框（原版也是），只靠间距和颜色区分；左右边距对称
        private int BuildBits(Panel host)
        {
            Panel divider = new Panel
            {
                Location = new Point(InnerX, 0),
                Size = new Size(InnerW, 1),
                BackColor = Color.FromArgb(180, 180, 180)
            };
            host.Controls.Add(divider);

            const int bgap = 8, bh = 26, blabel = 13, bpitch = bh + blabel + 5;
            const int bitTop = 10;
            int bw = (InnerW - 3 * bgap) / 16;
            int gridW = 16 * bw + 3 * bgap;
            int bleft = (InnerW - gridW) / 2;      // 左右边距相等

            Font bitFont = new Font("Consolas", 12F, FontStyle.Bold);
            Font lblFont = new Font("Consolas", 8F);
            for (int r = 0; r < 4; r++)
            {
                int rowY = bitTop + r * bpitch;
                for (int p = 0; p < 16; p++)
                {
                    int bit = 63 - (r * 16 + p);
                    int g = p / 4;
                    int bx = InnerX + bleft + g * (4 * bw + bgap) + (p % 4) * bw;
                    Button b = new Button
                    {
                        Location = new Point(bx, rowY),
                        Size = new Size(bw, bh),
                        FlatStyle = FlatStyle.Flat,
                        Font = bitFont,
                        BackColor = _bg,
                        Text = "0",
                        TabStop = false
                    };
                    b.FlatAppearance.BorderSize = 0;
                    b.FlatAppearance.MouseOverBackColor = Color.FromArgb(232, 240, 252);
                    b.FlatAppearance.MouseDownBackColor = Color.FromArgb(210, 226, 248);
                    int bitIndex = bit;
                    b.Click += delegate(object s, EventArgs e)
                    {
                        _c.FlipBit(bitIndex);
                        UpdateUi();
                        Focus();
                    };
                    _bitBtn[bit] = b;
                    host.Controls.Add(b);
                }
                for (int g = 0; g < 4; g++)
                {
                    // 组号标在它对应的那一位（该组最低位）的正下方，和 Windows 计算器一样
                    // 标签比位按钮宽（2 倍），但中心仍对准那一位，避免两位数被截断；
                    // 标签没有边框和底色，最右那个盒子略微伸出面板也不影响观感
                    int lowBit = 60 - r * 16 - g * 4;
                    int bx = InnerX + bleft + g * (4 * bw + bgap) + 3 * bw;
                    Label l = new Label
                    {
                        Text = lowBit.ToString(),
                        Location = new Point(bx - bw / 2, rowY + bh),
                        Size = new Size(2 * bw, blabel),
                        TextAlign = ContentAlignment.MiddleCenter,
                        Font = lblFont,
                        ForeColor = Color.Gray
                    };
                    host.Controls.Add(l);
                }
            }
            return bitTop + 4 * bpitch + 8;
        }

        public ProgCalc Engine { get { return _c; } }

        // 主显示字号：默认 16pt，内容太长（比如 64 位二进制）时逐级缩小，保证不截断
        private void FitDisplayFont(string text)
        {
            float size = DispSizes[DispSizes.Length - 1];
            if (!string.IsNullOrEmpty(text))
            {
                using (Bitmap bmp = new Bitmap(1, 1))
                using (Graphics g = Graphics.FromImage(bmp))
                {
                    foreach (float pt in DispSizes)
                    {
                        using (Font f = new Font("Consolas", pt, FontStyle.Bold))
                        {
                            if (g.MeasureString(text, f, PointF.Empty,
                                                StringFormat.GenericTypographic).Width <= InnerW - 4)
                            {
                                size = pt;
                                break;
                            }
                        }
                    }
                }
            }
            if (_dispFont == null || _dispFont.Size != size)
            {
                Font nf = new Font("Consolas", size, FontStyle.Bold);
                Font old = _dispFont;
                _dispFont = nf;
                _lblDisp.Font = nf;
                if (old != null) old.Dispose();
            }
        }

        // 数值区字号：挑能放下该行最长内容的最大字号（放不下就缩小，保证不截断）
        private static Font FitValueFont(int availPx, int maxChars)
        {
            using (Bitmap bmp = new Bitmap(1, 1))
            using (Graphics g = Graphics.FromImage(bmp))
            {
                foreach (float pt in new float[] { 11F, 10F, 9F, 8F, 7.5F, 7F, 6.5F, 6F })
                {
                    Font f = new Font("Consolas", pt);
                    SizeF s = g.MeasureString(new string('0', maxChars), f, PointF.Empty,
                                              StringFormat.GenericTypographic);
                    if (s.Width <= availPx) return f;
                    f.Dispose();
                }
            }
            return new Font("Consolas", 6F);
        }

        private static string KeyText(string id)
        {
            switch (id)
            {
                case "lsh": return "<<";
                case "rsh": return ">>";
                case "clear": return "C";
                case "ce": return "CE";
                case "back": return "←";
                case "/": return "÷";
                case "*": return "×";
                case "-": return "−";
                case "neg": return "±";
            }
            return id;
        }

        private void Press(string id)
        {
            switch (id)
            {
                case "clear": _c.ClearAll(); break;
                case "ce": _c.ClearEntry(); break;
                case "back": _c.Backspace(); break;
                case "neg": _c.Unary("neg"); break;
                case "=": _c.PressEquals(); break;
                case "lsh": _c.SetOp("lsh"); break;
                case "rsh": _c.SetOp("rsh"); break;
                case "and": _c.SetOp("and"); break;
                case "or": _c.SetOp("or"); break;
                case "%":
                case "/":
                case "*":
                case "-":
                case "+":
                    _c.SetOp(id);
                    break;
                default:
                    if (id.Length == 1) _c.InputDigit(id[0]);
                    break;
            }
            UpdateUi();
        }

        // 键盘：可打印字符走这里
        public bool HandleChar(char ch)
        {
            char u = char.ToUpperInvariant(ch);
            if (u >= '0' && u <= '9') { _c.InputDigit(u); UpdateUi(); return true; }
            if (u >= 'A' && u <= 'F') { _c.InputDigit(u); UpdateUi(); return true; }
            switch (ch)
            {
                case '+': _c.SetOp("+"); break;
                case '-': _c.SetOp("-"); break;
                case '*': _c.SetOp("*"); break;
                case '/': _c.SetOp("/"); break;
                case '%': _c.SetOp("%"); break;
                case '&': _c.SetOp("and"); break;
                case '|': _c.SetOp("or"); break;
                case '^': _c.SetOp("xor"); break;
                case '~': _c.Unary("not"); break;
                case '<': _c.SetOp("lsh"); break;
                case '>': _c.SetOp("rsh"); break;
                case '=': _c.PressEquals(); break;
                default: return false;
            }
            UpdateUi();
            return true;
        }

        // 键盘：功能键走这里
        public bool HandleKey(Keys k)
        {
            switch (k)
            {
                case Keys.Back: _c.Backspace(); break;
                case Keys.Enter: _c.PressEquals(); break;
                case Keys.Delete: _c.ClearEntry(); break;
                case Keys.Escape: _c.ClearAll(); break;
                default: return false;
            }
            UpdateUi();
            return true;
        }

        public void UpdateUi()
        {
            _lblExpr.Text = _c.Expr;
            _lblDisp.Text = _c.Display();
            FitDisplayFont(_lblDisp.Text);

            for (int i = 0; i < 4; i++)
            {
                bool sel = _c.Radix == RadixVals[i];
                _radixRow[i].BackColor = sel ? Color.FromArgb(232, 240, 252) : _bg;
                _radixBar[i].Visible = sel;
                string[] lines = _c.RadixLines(RadixVals[i]);
                _radixVal[i].Text = lines[0];
                if (i == 3 && _radixVal2 != null) _radixVal2.Text = lines[1];
            }

            for (int i = 0; i < 4; i++)
            {
                bool sel = _c.Width == WidthVals[i];
                _widthBtn[i].BackColor = sel ? Color.FromArgb(0, 120, 212) : SystemColors.Control;
                _widthBtn[i].ForeColor = sel ? Color.White : SystemColors.ControlText;
            }

            for (int b = 0; b < 64; b++)
            {
                Button btn = _bitBtn[b];
                if (btn == null) continue;
                bool on = ((_c.Value >> b) & 1UL) != 0;
                btn.Text = on ? "1" : "0";
                btn.Enabled = b < _c.Width;
                btn.ForeColor = on ? Color.FromArgb(0, 90, 158) : SystemColors.ControlText;
            }

            for (int d = 0; d < 16; d++)
            {
                if (_digitBtn[d] != null) _digitBtn[d].Enabled = d < _c.Radix;
            }

            for (int i = 0; i < ShiftVals.Length; i++)
            {
                _shiftItem[i].Checked = ShiftVals[i] == _c.ShiftMode;
            }
        }
    }
}
