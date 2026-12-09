package ru.pack.panel

import java.io.ByteArrayOutputStream

/** TSPL BITMAP packs black dots MSB-first. No text/code from an order becomes a printer command. */
object Tspl {
    fun bitmap(width: Int, height: Int, black: (Int, Int) -> Boolean): ByteArray {
        require(width in 1..864 && height in 1..2400)
        val stride = (width + 7) / 8
        val data = ByteArray(stride * height)
        for (y in 0 until height) for (x in 0 until width) if (black(x, y)) {
            val index = y * stride + x / 8
            data[index] = (data[index].toInt() or (0x80 ushr (x % 8))).toByte()
        }
        return data
    }

    fun page(
        widthMm: Double,
        heightMm: Double,
        gapMm: Double,
        width: Int,
        height: Int,
        dots: ByteArray,
    ): ByteArray {
        require(widthMm in 20.0..108.0 && heightMm in 10.0..300.0 && gapMm in 0.0..10.0)
        require(dots.size == ((width + 7) / 8) * height && width in 1..864 && height in 1..2400)
        fun number(value: Double) = java.lang.String.format(java.util.Locale.US, "%.2f", value)
        return ByteArrayOutputStream()
            .apply {
                write(
                    ("SIZE ${number(widthMm)} mm,${number(heightMm)} mm\r\nGAP ${number(gapMm)} mm,0 mm\r\nDIRECTION 1\r\nREFERENCE 0,0\r\nCLS\r\nBITMAP 0,0,${(width+7)/8},$height,0,")
                        .toByteArray(Charsets.US_ASCII)
                )
                write(dots)
                write("\r\nPRINT 1,1\r\n".toByteArray(Charsets.US_ASCII))
            }
            .toByteArray()
    }
}
