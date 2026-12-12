package ru.pack.panel

import org.junit.Assert.*
import org.junit.Test

class ScanCodecTest {
    @Test
    fun fullDataMatrixRetainsAscii29SerialAndCryptographicTail() {
        val raw =
            "0104660291070982215LYt2UggT*5gI\u001d91EE12\u001d92JGnr14nXYedcp3o7pJlmZxCT/MhARgMYHaJFcnPwr6M="
        val bytes = (raw + "\r\n").toByteArray()
        assertEquals(raw, ScanCodec.decode(bytes, bytes.size, null))
        assertEquals(2, ScanCodec.decode(bytes, bytes.size, null)!!.count { it == '\u001d' })
    }

    @Test
    fun malformedLengthsDoNotScanTruncatedMarks() {
        assertNull(ScanCodec.decode(byteArrayOf(1, 2), 3, null))
        assertNull(ScanCodec.decode(ByteArray(4097) { 65 }, 4097, null))
        assertNull(ScanCodec.decode(null, 0, ""))
    }

    @Test
    fun textFallbackOnlyRemovesScannerLineTerminators() {
        assertEquals(" 0123\u001d", ScanCodec.decode(null, 0, " 0123\u001d\r\n"))
        assertEquals("ii50210823737", ScanCodec.decode(null, 0, "ii50210823737\n"))
    }
}
