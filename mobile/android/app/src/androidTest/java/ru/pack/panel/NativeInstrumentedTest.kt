package ru.pack.panel

import android.content.Intent
import android.graphics.Color
import android.graphics.Paint
import android.graphics.pdf.PdfDocument
import android.view.View
import android.view.ViewGroup
import android.view.inputmethod.EditorInfo
import android.widget.Button
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import java.io.ByteArrayOutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.SocketTimeoutException
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import javax.net.ssl.HttpsURLConnection
import kotlin.concurrent.thread
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Uses the actual Android PDF renderer, KeyStore, broadcasts and TCP stack. No printer/market
 * credentials.
 */
@RunWith(AndroidJUnit4::class)
class NativeInstrumentedTest {
    private val context
        get() = InstrumentationRegistry.getInstrumentation().targetContext

    private fun views(view: View): List<View> =
        listOf(view) +
            if (view is ViewGroup) (0 until view.childCount).flatMap { views(view.getChildAt(it)) }
            else emptyList()

    @Test
    fun nativeAssemblyKeepsFocusBlocksEarlyPrintingAndReplaysTheSameScan() {
        val vault = Vault(context)
        val oldAuth = vault.get("auth")
        val oldPrinter = vault.get("printer")
        val uid = UUID.randomUUID().toString()
        val sessionId = UUID.randomUUID().toString()
        val scans = java.util.concurrent.CopyOnWriteArrayList<org.json.JSONObject>()
        val scansDone = CountDownLatch(2)
        val state =
            json(
                "id" to sessionId,
                "status" to "scanning",
                "revision" to 1,
                "lease_token" to UUID.randomUUID().toString(),
                "posting_number" to "native-test",
                "items" to org.json.JSONArray(),
                "need" to 1,
                "scanned" to 1,
                "data" to json("status" to "pending", "can_verify" to false),
                "labels" to
                    org.json
                        .JSONArray()
                        .put(
                            json(
                                "id" to UUID.randomUUID().toString(),
                                "status" to "ready",
                                "posting_number" to "native-test",
                                "url" to "/blocked.pdf",
                            )
                        ),
            )
        TinyHttps { path, body ->
                val value =
                    when {
                        path.endsWith("/bootstrap") ->
                            json(
                                "protocol" to 1,
                                "csrf" to "test-csrf",
                                "day" to "2026-12-09",
                                "user" to
                                    json(
                                        "id" to uid,
                                        "login" to "tester",
                                        "sections" to org.json.JSONArray(listOf("pack", "returns")),
                                    ),
                                "accounts" to
                                    json(
                                        "pack" to org.json.JSONArray(),
                                        "returns" to org.json.JSONArray(),
                                    ),
                            )
                        path.endsWith("/current") -> json("session" to null)
                        path.contains("/board") ->
                            json("count" to 0, "assembled" to 0, "queue" to org.json.JSONArray())
                        path.endsWith("/open") -> json("ok" to true, "session" to state)
                        path.endsWith("/scan") -> {
                            scans.add(org.json.JSONObject(body.toString(Charsets.UTF_8)))
                            scansDone.countDown()
                            if (scans.size == 1) return@TinyHttps null
                            json("ok" to true, "session" to state)
                        }
                        else -> json("session" to state)
                    }
                Reply(value.toString().toByteArray())
            }
            .use { server ->
                try {
                    vault.put("printer", null)
                    vault.put(
                        "auth",
                        json(
                            "server" to "https://127.0.0.1:${server.port}",
                            "session_token" to "native-test-token",
                            "csrf" to "test-csrf",
                            "user" to json("id" to uid),
                        ),
                    )
                    ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                        fun waitFor(predicate: (List<View>) -> Boolean) {
                            val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(30)
                            while (System.nanoTime() < until) {
                                val found = java.util.concurrent.atomic.AtomicBoolean(false)
                                scenario.onActivity {
                                    found.set(predicate(views(it.window.decorView)))
                                }
                                if (found.get()) return
                                Thread.sleep(100)
                            }
                            fail("Native screen did not reach the expected state")
                        }
                        fun broadcast(code: String) {
                            context.sendBroadcast(
                                Intent("android.intent.ACTION_DECODE_DATA")
                                    .setPackage(context.packageName)
                                    .putExtra("barcode", code.toByteArray())
                                    .putExtra("length", code.toByteArray().size)
                            )
                        }
                        waitFor { all -> all.filterIsInstance<ScanField>().any { it.isFocused } }
                        broadcast("8885020504446")
                        waitFor { all ->
                            all.filterIsInstance<Button>().any { it.text == "Печать на XP-420B" }
                        }
                        scenario.onActivity { activity ->
                            val all = views(activity.window.decorView)
                            assertFalse(
                                all.filterIsInstance<Button>()
                                    .first { it.text == "Печать на XP-420B" }
                                    .isEnabled
                            )
                            assertFalse(
                                all.filterIsInstance<Button>()
                                    .first { it.text == "Открыть / сохранить PDF" }
                                    .isEnabled
                            )
                        }
                        val code = "0104660291070982215TWoSpmbKLXri\u001d91EE12\u001d92abc+/="
                        broadcast(code)
                        waitFor { all ->
                            all.filterIsInstance<Button>().any {
                                it.text == "Повторить прежний запрос"
                            }
                        }
                        scenario.onActivity { activity ->
                            val all = views(activity.window.decorView)
                            val field = all.filterIsInstance<ScanField>().single()
                            assertTrue(field.isFocused)
                            assertFalse(field.showSoftInputOnFocus)
                            assertNull(field.onCreateInputConnection(EditorInfo()))
                            all.filterIsInstance<Button>()
                                .first { it.text == "Повторить прежний запрос" }
                                .performClick()
                        }
                        assertTrue(scansDone.await(30, TimeUnit.SECONDS))
                        assertEquals(2, scans.size)
                        assertEquals(code, scans[0].text("code"))
                        assertEquals(scans[0].toString(), scans[1].toString())
                        waitFor { all ->
                            all.filterIsInstance<Button>().none {
                                it.text == "Повторить прежний запрос"
                            }
                        }
                    }
                } finally {
                    vault.put("auth", oldAuth)
                    vault.put("printer", oldPrinter)
                }
            }
    }

    @Test
    fun scannerFieldHasNoImeConnection() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            scenario.onActivity { activity ->
                val field = ScanField(activity)
                assertFalse(field.showSoftInputOnFocus)
                assertNull(field.onCreateInputConnection(EditorInfo()))
            }
        }
    }

    @Test
    fun urovoBroadcastPreservesGsAndSerialSymbols() {
        val code =
            "0104660291070982215TWoSpmbKLXri\u001d91EE12\u001d92p+JYO9T/fav8+g411wMQk450fqKEgR3WkKz/5Jx6QGw="
        val received = AtomicReference<String>()
        val latch = CountDownLatch(1)
        var scanner: UrovoScanner? = null
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            scenario.onActivity { activity ->
                scanner =
                    UrovoScanner(activity) { value, _ ->
                        received.set(value)
                        latch.countDown()
                    }
                scanner!!.start()
            }
            context.sendBroadcast(
                Intent("android.intent.ACTION_DECODE_DATA")
                    .setPackage(context.packageName)
                    .putExtra("barcode", code.toByteArray())
                    .putExtra("length", code.toByteArray().size)
            )
            assertTrue(latch.await(5, TimeUnit.SECONDS))
            assertEquals(code, received.get())
            scenario.onActivity { scanner!!.stop() }
        }
    }

    private fun labelPdf(bottomGapMm: Int = 0): ByteArray {
        val document = PdfDocument()
        try {
            val page =
                document.startPage(
                    PdfDocument.PageInfo.Builder(164, 113 + (bottomGapMm * 72 / 25.4).toInt(), 1)
                        .create()
                )
            page.canvas.drawColor(Color.WHITE)
            page.canvas.drawText(
                "PACK 123456",
                12f,
                40f,
                Paint().apply {
                    color = Color.BLACK
                    textSize = 16f
                },
            )
            document.finishPage(page)
            return ByteArrayOutputStream().also { document.writeTo(it) }.toByteArray()
        } finally {
            document.close()
        }
    }

    @Test
    fun serverGapDoesNotShrinkTheBarcodeRaster() {
        val network = NetworkPrinter(context, Vault(context))
        val regular =
            network.document(labelPdf(), json("width" to 58.0, "height" to 40.0, "gap" to 0))
        val withStrip =
            network.document(labelPdf(10), json("width" to 58.0, "height" to 40.0, "gap" to 10))
        assertArrayEquals(regular, withStrip)
    }

    @Test
    fun pdfIsSentAsTsplOnceEvenAfterReceiptRetry() {
        val starts = AtomicInteger()
        val finishes = AtomicInteger()
        val pdf = labelPdf()
        TinyHttps { path, _ ->
                when {
                    path.endsWith("/pdf") -> Reply(pdf, "application/pdf")
                    path.endsWith("/start") -> {
                        starts.incrementAndGet()
                        Reply(
                            "{\"dispatch\":true,\"delivery_token\":\"${UUID.randomUUID()}\"}"
                                .toByteArray()
                        )
                    }
                    else -> {
                        finishes.incrementAndGet()
                        Reply("{\"ok\":true}".toByteArray())
                    }
                }
            }
            .use { apiServer ->
                ServerSocket(0).use { printer ->
                    val bytes = AtomicReference<ByteArray>()
                    val done = CountDownLatch(1)
                    thread {
                        printer.accept().use { socket ->
                            bytes.set(socket.getInputStream().readBytes())
                        }
                        done.countDown()
                    }
                    val vault = Vault(context)
                    val previous = vault.get("printer")
                    try {
                        vault.put(
                            "printer",
                            json("host" to "127.0.0.1", "port" to printer.localPort, "gap" to 2),
                        )
                        val api =
                            PanelApi(
                                "https://127.0.0.1:${apiServer.port}",
                                "test-session",
                                "test-csrf",
                            )
                        val job =
                            json(
                                "id" to UUID.randomUUID().toString(),
                                "state" to "prepared",
                                "dispatch_token" to UUID.randomUUID().toString(),
                                "url" to "/job/pdf",
                                "profile" to json("width" to 58.0, "height" to 40.0),
                            )
                        val network = NetworkPrinter(context, vault)
                        val scope = "test-${UUID.randomUUID()}"
                        assertEquals("Отправлено на XP-420B", network.deliver(api, scope, job))
                        assertTrue(done.await(5, TimeUnit.SECONDS))
                        val raw = bytes.get().toString(Charsets.ISO_8859_1)
                        assertTrue(raw.startsWith("SIZE 58.00 mm,40.00 mm\r\n"))
                        assertTrue(raw.contains("BITMAP 0,0,58,320,0,"))
                        assertTrue(raw.endsWith("\r\nPRINT 1,1\r\n"))
                        assertTrue(bytes.get().size > 18_560)
                        network.deliver(api, scope, job)
                        assertEquals(1, starts.get())
                        assertEquals(2, finishes.get())
                        printer.soTimeout = 500
                        try {
                            printer.accept().close()
                            fail("A receipt retry must not send to TCP again")
                        } catch (_: SocketTimeoutException) {}
                    } finally {
                        vault.put("printer", previous)
                    }
                }
            }
    }

    @Test
    fun lostDispatchReplyNeverCausesAutomaticPhysicalRetry() {
        val starts = AtomicInteger()
        val pdf = labelPdf()
        TinyHttps { path, _ ->
                when {
                    path.endsWith("/pdf") -> Reply(pdf, "application/pdf")
                    path.endsWith("/start") -> {
                        starts.incrementAndGet()
                        null
                    } // Permission may have been consumed.
                    else -> Reply("{\"ok\":true}".toByteArray())
                }
            }
            .use { server ->
                ServerSocket(0).use { printer ->
                    val vault = Vault(context)
                    val previous = vault.get("printer")
                    try {
                        vault.put(
                            "printer",
                            json("host" to "127.0.0.1", "port" to printer.localPort),
                        )
                        val api = PanelApi("https://127.0.0.1:${server.port}")
                        val network = NetworkPrinter(context, vault)
                        val scope = "test-${UUID.randomUUID()}"
                        val job =
                            json(
                                "id" to UUID.randomUUID().toString(),
                                "state" to "prepared",
                                "dispatch_token" to UUID.randomUUID().toString(),
                                "url" to "/job/pdf",
                                "profile" to json("width" to 58.0, "height" to 40.0),
                            )
                        try {
                            network.deliver(api, scope, job)
                            fail("Lost permission must remain uncertain")
                        } catch (_: IllegalStateException) {}
                        printer.accept().use { assertEquals(-1, it.getInputStream().read()) }
                        assertTrue(network.deliver(api, scope, job).contains("не подтверждён"))
                        assertEquals(1, starts.get())
                        printer.soTimeout = 500
                        try {
                            printer.accept().close()
                            fail("Must not reconnect for an uncertain job")
                        } catch (_: SocketTimeoutException) {}
                    } finally {
                        vault.put("printer", previous)
                    }
                }
            }
    }
}

internal data class Reply(val bytes: ByteArray, val type: String = "application/json")

internal class TinyHttps(private val handle: (String, ByteArray) -> Reply?) : AutoCloseable {
    private val cert = HeldCertificate.Builder().addSubjectAlternativeName("127.0.0.1").build()
    private val tls = HandshakeCertificates.Builder().heldCertificate(cert).build()
    private val server =
        tls.sslContext().serverSocketFactory.createServerSocket(0, 10, InetAddress.getByName("127.0.0.1"))
    private val original = HttpsURLConnection.getDefaultSSLSocketFactory()

    init {
        val trust = HandshakeCertificates.Builder().addTrustedCertificate(cert.certificate).build()
        HttpsURLConnection.setDefaultSSLSocketFactory(trust.sslSocketFactory())
    }

    val port
        get() = server.localPort

    @Volatile private var running = true
    private val worker = thread {
        while (running) try {
            server.accept().use { socket ->
                socket.soTimeout = 5000
                val input = socket.getInputStream()
                fun line(): String {
                    val out = ByteArrayOutputStream()
                    while (true) {
                        val b = input.read()
                        if (b < 0 || b == 10) break
                        out.write(b)
                    }
                    return out.toString("US-ASCII").trimEnd('\r')
                }
                val request = line().split(' ')
                if (request.size < 2) return@use
                var length = 0
                while (true) {
                    val h = line()
                    if (h.isEmpty()) break
                    if (h.startsWith("Content-Length:", true))
                        length = h.substringAfter(':').trim().toInt()
                }
                val body = ByteArray(length)
                var offset = 0
                while (offset < length) {
                    val n = input.read(body, offset, length - offset)
                    if (n < 0) break
                    offset += n
                }
                handle(request[1], body)?.let { reply ->
                    val output = socket.getOutputStream()
                    output.write(
                        "HTTP/1.1 200 OK\r\nContent-Type: ${reply.type}\r\nContent-Length: ${reply.bytes.size}\r\nConnection: close\r\n\r\n"
                            .toByteArray()
                    )
                    output.write(reply.bytes)
                    output.flush()
                }
            }
        } catch (_: Exception) {
            if (running) throw IllegalStateException("Test HTTP server failed")
        }
    }

    override fun close() {
        running = false
        HttpsURLConnection.setDefaultSSLSocketFactory(original)
        server.close()
        worker.join(2000)
    }
}
