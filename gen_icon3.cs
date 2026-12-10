using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.IO;

class GenIcon3
{
    // 16x16 pixel-art Mario, modern palette (red cap/shirt, blue overalls)
    // . = transparent  R = red  U = blue  B = brown  S = skin  K = black
    static readonly string[] PixelMap = new string[]
    {
        "....RRRRRRR.....",
        "...RRRRRRRRRRR..",
        "...BBBSSSKS.....",
        "..BSBSSSSKSS....",
        "..BSBBSSSSKS....",
        "..BBSSSSSSKK....",
        "...SSKKKKKK.....",
        "..RRRRRUURRR....",
        ".RRRRRRUURRRR...",
        ".SSRRRUUUURRSS..",
        ".SSSUUUUUUUSSS..",
        ".SSUUUUUUUUUSS..",
        "..UUUU...UUUU...",
        "..UUU.....UUU...",
        ".BBBBB...BBBBB..",
        ".BBBBB...BBBBB..",
    };

    static readonly System.Collections.Generic.Dictionary<char, Color> Palette =
        new System.Collections.Generic.Dictionary<char, Color>
        {
            { 'R', Color.FromArgb(229, 37, 33) },   // mario red
            { 'U', Color.FromArgb(21, 96, 173) },   // overalls blue
            { 'B', Color.FromArgb(107, 62, 30) },   // brown (hair / shoes)
            { 'S', Color.FromArgb(251, 199, 155) }, // skin
            { 'K', Color.FromArgb(26, 26, 26) },    // near black
        };

    static Bitmap Draw(int size)
    {
        var bmp = new Bitmap(size, size);
        using (var g = Graphics.FromImage(bmp))
        {
            g.PixelOffsetMode = PixelOffsetMode.Half;
            g.InterpolationMode = InterpolationMode.NearestNeighbor; // crisp pixels
            using (var tiny = new Bitmap(16, 16))
            {
                for (int y = 0; y < 16; y++)
                {
                    string row = PixelMap[y];
                    for (int x = 0; x < 16; x++)
                    {
                        char c = x < row.Length ? row[x] : '.';
                        if (c == '.') continue;
                        tiny.SetPixel(x, y, Palette[c]);
                    }
                }
                g.DrawImage(tiny, 0, 0, size, size);
            }
        }
        return bmp;
    }

    static void Main()
    {
        int[] sizes = { 256, 64, 48, 32, 16 };
        var pngs = new System.Collections.Generic.List<byte[]>();
        foreach (int s in sizes)
        {
            using (var bmp = Draw(s))
            using (var ms = new MemoryStream())
            {
                bmp.Save(ms, ImageFormat.Png);
                pngs.Add(ms.ToArray());
            }
        }
        using (var ico = File.Create(@"C:\ws\code\sscom\SerialAssist\app.ico"))
        using (var w = new BinaryWriter(ico))
        {
            w.Write((short)0); w.Write((short)1); w.Write((short)sizes.Length);
            int offset = 6 + 16 * sizes.Length;
            for (int i = 0; i < sizes.Length; i++)
            {
                int s = sizes[i];
                w.Write((byte)(s >= 256 ? 0 : s));
                w.Write((byte)(s >= 256 ? 0 : s));
                w.Write((byte)0);
                w.Write((byte)0);
                w.Write((short)1);
                w.Write((short)32);
                w.Write(pngs[i].Length);
                w.Write(offset);
                offset += pngs[i].Length;
            }
            foreach (var png in pngs) w.Write(png);
        }
        using (var big = Draw(256))
            big.Save(@"C:\Users\lewzha01\AppData\Local\Temp\opencode\mario_preview.png", ImageFormat.Png);
        Console.WriteLine("MARIO ICON OK");
    }
}
