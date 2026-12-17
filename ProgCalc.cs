using System;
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
    }

    // 程序员计算器面板（参考 Windows 计算器的程序员页布局）。
    // 结构：算式 + 主显示 → HEX/DEC/OCT/BIN 四行 → 位宽 → 位运算 → 移位方式 → 键盘
    //       → 记忆功能区 → [底部停靠] 分隔线 + 64 位位图。
    // 位图钉在面板最下面（和 Windows 计算器一样），位按钮无边框，组号标在它对应的那个位的正下方。
    // 键盘区沿用原版的 5 列布局，括号（表达式栈）不支持，位置换成 AND / OR。
    public class CalcPanel : Panel
    {
        private const int InnerX = 8;
        private const int InnerW = 380;
        private const int ValX = 46;          // 四进制数值起点（HEX 标签右边）

        private static readonly string[] RadixNames = { "HEX", "DEC", "OCT", "BIN" };
        private static readonly int[] RadixVals = { 16, 10, 8, 2 };
        // 每行最长可能的字符数：HEX 16 位、DEC 有符号 20 位、OCT 22 位、BIN 64 位
        private static readonly int[] RadixMaxChars = { 16, 20, 22, 64 };
        private static readonly string[] WidthNames = { "QWORD", "DWORD", "WORD", "BYTE" };
        private static readonly int[] WidthVals = { 64, 32, 16, 8 };
        private static readonly string[] ShiftNames = { "算术移位", "逻辑移位", "循环移位", "带进位循环移位" };
        private static readonly string[] ShiftVals = { "arith", "logical", "rotate", "rotate_carry" };
        private static readonly string[] MemOps = { "mc", "mr", "ms", "m+", "m-" };
        private static readonly string[] MemText = { "MC", "MR", "MS", "M+", "M−" };

        private readonly ProgCalc _c = new ProgCalc();
        private readonly Color _bg;
        private Label _lblExpr, _lblDisp, _lblMem;
        private readonly Panel[] _radixRow = new Panel[4];
        private readonly Panel[] _radixBar = new Panel[4];
        private readonly Label[] _radixVal = new Label[4];
        private readonly Button[] _widthBtn = new Button[4];
        private readonly Button[] _bitBtn = new Button[64];
        private readonly Button[] _digitBtn = new Button[16];
        private Button _btnClear;
        private ComboBox _cmbShift;
        private ulong _mem = 0;

        public CalcPanel()
        {
            SetStyle(ControlStyles.Selectable, true);
            TabStop = true;
            Font = new Font("Microsoft YaHei UI", 9F);
            _bg = BackColor;

            int y = 6;

            // ---- 算式 + 主显示 ----
            _lblExpr = new Label
            {
                Location = new Point(InnerX, y),
                Size = new Size(InnerW, 16),
                TextAlign = ContentAlignment.MiddleRight,
                ForeColor = Color.Gray
            };
            Controls.Add(_lblExpr);
            y += 18;
            _lblDisp = new Label
            {
                Location = new Point(InnerX, y),
                Size = new Size(InnerW, 32),
                TextAlign = ContentAlignment.MiddleRight,
                Font = new Font("Consolas", 16F, FontStyle.Bold)
            };
            Controls.Add(_lblDisp);
            y += 40;

            // ---- 四进制显示（HEX / DEC / OCT / BIN），点哪行就按哪行输入 ----
            // 每行字号按自身最长内容自适应：HEX/DEC/OCT 保持大字号，只有 BIN 需要缩到能放下 64 位
            for (int i = 0; i < 4; i++)
            {
                int idx = i;
                Font valFont = FitValueFont(InnerW - ValX - 4, RadixMaxChars[i]);
                Panel row = new Panel { Location = new Point(InnerX, y), Size = new Size(InnerW, 22), BackColor = _bg };
                Panel bar = new Panel
                {
                    Location = new Point(0, 3),
                    Size = new Size(3, 16),
                    BackColor = Color.FromArgb(0, 120, 212),
                    Visible = false
                };
                Label nm = new Label
                {
                    Text = RadixNames[i],
                    Location = new Point(8, 2),
                    Size = new Size(34, 18),
                    TextAlign = ContentAlignment.MiddleLeft
                };
                Label val = new Label
                {
                    Location = new Point(ValX, 2),
                    Size = new Size(InnerW - ValX, 18),
                    TextAlign = ContentAlignment.MiddleLeft,
                    Font = valFont
                };
                row.Controls.AddRange(new Control[] { bar, nm, val });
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
                _radixRow[i] = row;
                _radixBar[i] = bar;
                _radixVal[i] = val;
                Controls.Add(row);
                y += 22;
            }
            y += 8;

            int rowBtnW = (InnerW - 3 * 2) / 4;

            // ---- 位宽 ----
            for (int i = 0; i < 4; i++)
            {
                int idx = i;
                Button b = new Button
                {
                    Text = WidthNames[i],
                    Location = new Point(InnerX + i * (rowBtnW + 2), y),
                    Size = new Size(rowBtnW, 26),
                    FlatStyle = FlatStyle.Flat
                };
                b.Click += delegate(object s, EventArgs e)
                {
                    _c.SetWidth(WidthVals[idx]);
                    UpdateUi();
                    Focus();
                };
                _widthBtn[i] = b;
                Controls.Add(b);
            }
            y += 32;

            // ---- 位运算：AND / OR 在键盘里，其余四个放这里（原版在弹出面板里）----
            string[] bwOps = { "xor", "not", "nand", "nor" };
            string[] bwTxt = { "XOR", "NOT", "NAND", "NOR" };
            for (int i = 0; i < 4; i++)
            {
                string op = bwOps[i];
                Button b = new Button
                {
                    Text = bwTxt[i],
                    Location = new Point(InnerX + i * (rowBtnW + 2), y),
                    Size = new Size(rowBtnW, 26),
                    FlatStyle = FlatStyle.Flat
                };
                b.Click += delegate(object s, EventArgs e)
                {
                    if (op == "not") _c.Unary("not"); else _c.SetOp(op);
                    UpdateUi();
                    Focus();
                };
                Controls.Add(b);
            }
            y += 32;

            // ---- 移位方式（原版在"移位"弹出面板里）----
            Label lblShift = new Label { Text = "移位", Location = new Point(InnerX, y + 4), Size = new Size(34, 18) };
            _cmbShift = new ComboBox
            {
                Location = new Point(InnerX + 38, y),
                Size = new Size(InnerW - 38, 24),
                DropDownStyle = ComboBoxStyle.DropDownList
            };
            _cmbShift.Items.AddRange(ShiftNames);
            _cmbShift.SelectedIndexChanged += delegate(object s, EventArgs e)
            {
                if (_cmbShift.SelectedIndex >= 0)
                {
                    _c.SetShiftMode(ShiftVals[_cmbShift.SelectedIndex]);
                    UpdateUi();
                }
            };
            Controls.Add(lblShift);
            Controls.Add(_cmbShift);
            y += 32;

            // ---- 键盘：5 列 × 6 行，"=" 跨两列 ----
            const int kg = 3, kh = 32;
            int kw = (InnerW - 4 * kg) / 5;
            string[,] keys = new string[6, 5]
            {
                { "A", "lsh", "rsh", "clear", "back" },
                { "B", "and", "or", "%", "/" },
                { "C", "7", "8", "9", "*" },
                { "D", "4", "5", "6", "-" },
                { "E", "1", "2", "3", "+" },
                { "F", "neg", "0", "=", "=" },
            };
            for (int r = 0; r < 6; r++)
            {
                for (int c = 0; c < 5; c++)
                {
                    string id = keys[r, c];
                    if (id == "=" && c == 4) continue;      // 跨两列，只建一个
                    int w = (id == "=") ? (kw * 2 + kg) : kw;
                    Button b = new Button
                    {
                        Location = new Point(InnerX + c * (kw + kg), y + r * (kh + kg)),
                        Size = new Size(w, kh),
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
                    Controls.Add(b);
                }
            }
            y += 6 * (kh + kg) + 10;

            // ---- 记忆功能区（位图上移到面板底部后空出来的那一段）----
            Label lblMem = new Label { Text = "记忆", Location = new Point(InnerX, y + 4), Size = new Size(34, 18) };
            _lblMem = new Label
            {
                Location = new Point(InnerX + 38, y + 2),
                Size = new Size(InnerW - 38, 18),
                TextAlign = ContentAlignment.MiddleLeft,
                Font = new Font("Consolas", 9F),
                ForeColor = Color.Gray
            };
            Controls.Add(lblMem);
            Controls.Add(_lblMem);
            y += 24;
            int memW = (InnerW - 4 * 2) / 5;
            for (int i = 0; i < 5; i++)
            {
                string op = MemOps[i];
                Button b = new Button
                {
                    Text = MemText[i],
                    Location = new Point(InnerX + i * (memW + 2), y),
                    Size = new Size(memW, 26),
                    FlatStyle = FlatStyle.Flat
                };
                b.Click += delegate(object s, EventArgs e) { MemOp(op); };
                Controls.Add(b);
            }
            y += 32;

            // ---- 底部停靠：分隔线 + 64 位位图（4 行 × 16 位，按半字节分组）----
            // 位按钮无边框（原版也是），只靠间距和颜色区分；左右边距对称
            const int bgap = 8, bh = 26, blabel = 13, bpitch = bh + blabel + 5;
            const int bitTop = 10;
            int bw = (InnerW - 3 * bgap) / 16;
            int gridW = 16 * bw + 3 * bgap;
            int bleft = (InnerW - gridW) / 2;      // 左右边距相等
            Panel bitHost = new Panel
            {
                Dock = DockStyle.Bottom,
                Height = bitTop + 4 * bpitch + 6,
                BackColor = _bg
            };
            Panel divider = new Panel
            {
                Location = new Point(InnerX, 0),
                Size = new Size(InnerW, 1),
                BackColor = Color.FromArgb(180, 180, 180)
            };
            bitHost.Controls.Add(divider);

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
                    bitHost.Controls.Add(b);
                }
                for (int g = 0; g < 4; g++)
                {
                    // 组号标在它对应的那一位（该组最低位）的正下方，和 Windows 计算器一样
                    int lowBit = 60 - r * 16 - g * 4;
                    int bx = InnerX + bleft + g * (4 * bw + bgap) + 3 * bw;
                    Label l = new Label
                    {
                        Text = lowBit.ToString(),
                        Location = new Point(bx, rowY + bh),
                        Size = new Size(bw, blabel),
                        TextAlign = ContentAlignment.MiddleCenter,
                        Font = lblFont,
                        ForeColor = Color.Gray
                    };
                    bitHost.Controls.Add(l);
                }
            }
            Controls.Add(bitHost);

            UpdateUi();
        }

        public ProgCalc Engine { get { return _c; } }

        // 数值区字号：挑能放下该行最长内容的最大字号（放不下就缩小，保证不截断）
        private static Font FitValueFont(int availPx, int maxChars)
        {
            using (Bitmap bmp = new Bitmap(1, 1))
            using (Graphics g = Graphics.FromImage(bmp))
            {
                foreach (float pt in new float[] { 10F, 9F, 8F, 7.5F, 7F, 6.5F, 6F })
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
                case "back": return "←";
                case "and": return "AND";
                case "or": return "OR";
                case "/": return "÷";
                case "*": return "×";
                case "-": return "−";
                case "neg": return "±";
            }
            return id;
        }

        // 记忆功能：单槽存储，按当前位宽截断
        private void MemOp(string op)
        {
            ulong mask = _c.Mask;
            switch (op)
            {
                case "mc": _mem = 0; break;
                case "mr":
                    if (_c.Error != null) _c.ClearAll();
                    _c.Value = _mem & mask;
                    _c.Typing = false;
                    break;
                case "ms": _mem = _c.Value & mask; break;
                case "m+": _mem = (_mem + _c.Value) & mask; break;
                case "m-": _mem = (_mem - _c.Value) & mask; break;
            }
            UpdateUi();
            Focus();
        }

        private void Press(string id)
        {
            switch (id)
            {
                case "clear":
                    if (_c.Value == 0) _c.ClearAll(); else _c.ClearEntry();
                    break;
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

            for (int i = 0; i < 4; i++)
            {
                bool sel = _c.Radix == RadixVals[i];
                _radixRow[i].BackColor = sel ? Color.FromArgb(232, 240, 252) : _bg;
                _radixBar[i].Visible = sel;
                _radixVal[i].Text = _c.RadixText(RadixVals[i]);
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

            _btnClear.Text = (_c.Value == 0) ? "C" : "CE";

            _lblMem.Text = _c.FormatIn(_mem & _c.Mask, _c.Radix);
            _lblMem.ForeColor = (_mem & _c.Mask) != 0 ? Color.FromArgb(0, 90, 158) : Color.Gray;

            for (int i = 0; i < ShiftVals.Length; i++)
            {
                if (ShiftVals[i] == _c.ShiftMode && _cmbShift.SelectedIndex != i) _cmbShift.SelectedIndex = i;
            }
        }
    }
}
