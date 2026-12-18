using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using System.Threading.Tasks;

namespace NesCore.Video
{
    public struct Colour
    {
        private readonly byte red;
        private readonly byte green;
        private readonly byte blue;

        public Colour(byte red, byte green, byte blue)
        {
            this.red = red;
            this.green = green;
            this.blue = blue;
        }

        public byte Red { get { return red; } }
        public byte Green { get { return green; } }
        public byte Blue { get { return blue; } }

        public static readonly Colour Black = new Colour(0, 0, 0);
    }
}
