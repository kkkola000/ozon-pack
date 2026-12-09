package ru.pack.panel

import java.util.Locale
import org.junit.Assert.*
import org.junit.Test

class TsplTest {
    @Test
    fun bitmapUsesEightDotsPerByteAndDoesNotWrapRows() {
        val data = Tspl.bitmap(9, 2) { x, y -> y == 0 && (x == 0 || x == 8) }
        assertArrayEquals(byteArrayOf(0x80.toByte(), 0x80.toByte(), 0, 0), data)
    }

    @Test
    fun packetContainsPhysicalSizeAndOnePrintCommand() {
        val locale = Locale.getDefault()
        try {
            Locale.setDefault(Locale("ru", "RU"))
            val bytes = Tspl.page(58.0, 40.0, 2.0, 8, 1, byteArrayOf(0x81.toByte()))
            val text = bytes.toString(Charsets.ISO_8859_1)
            assertTrue(text.startsWith("SIZE 58.00 mm,40.00 mm\r\nGAP 2.00 mm,0 mm\r\n"))
            assertTrue(text.contains("BITMAP 0,0,1,1,0,"))
            assertTrue(text.endsWith("\r\nPRINT 1,1\r\n"))
            assertEquals(1, "PRINT 1,1".toRegex().findAll(text).count())
        } finally {
            Locale.setDefault(locale)
        }
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsUnsupportedA4Paper() {
        Tspl.page(210.0, 297.0, 2.0, 8, 1, byteArrayOf(0))
    }
}
