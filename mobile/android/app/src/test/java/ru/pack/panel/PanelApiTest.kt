package ru.pack.panel

import java.io.IOException
import java.net.InetAddress
import javax.net.ssl.HttpsURLConnection
import kotlin.concurrent.thread
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.junit.Assert.*
import org.junit.Test

class PanelApiTest {
    @Test
    fun requiresHttpsForBothNewAndSavedSessions() {
        for (value in
            listOf(
                "file:///tmp/panel",
                "http://example.com",
                "http://192.168.1.2:8001/",
                "http://127.0.0.1",
                "HTTP://example.com",
                "https://user:password@example.com",
                "https://example.com/pack",
                "https://example.com?token=1",
                "https://example.com#test",
                "https://example.com:70000",
                "https://example.com:",
                "invalid address",
            )) {
            assertThrows(IllegalArgumentException::class.java) { PanelApi(value) }
            assertThrows(IllegalArgumentException::class.java) { PanelApi(value, "old", "csrf") }
        }
        assertEquals("https://192.0.2.1", PanelApi.normalize("https://192.0.2.1/"))
        assertEquals("https://panel.example.org", PanelApi.normalize(" HTTPS://panel.example.org "))
    }

    private fun withTlsResponse(status: String, headers: String, test: (PanelApi) -> Unit) {
        val cert = HeldCertificate.Builder().addSubjectAlternativeName("127.0.0.1").build()
        val serverTls = HandshakeCertificates.Builder().heldCertificate(cert).build()
        val clientTls = HandshakeCertificates.Builder().addTrustedCertificate(cert.certificate).build()
        val original = HttpsURLConnection.getDefaultSSLSocketFactory()
        val server = serverTls.sslContext().serverSocketFactory
            .createServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))
        val worker = thread {
            server.accept().use { socket ->
                socket.soTimeout = 5000
                val input = socket.getInputStream().bufferedReader()
                while (input.readLine()?.isNotEmpty() == true) {}
                val body = "not-json"
                socket.getOutputStream().write(
                    "HTTP/1.1 $status\r\n$headers\r\nContent-Length: ${body.length}\r\nConnection: close\r\n\r\n$body"
                        .toByteArray()
                )
            }
        }
        try {
            HttpsURLConnection.setDefaultSSLSocketFactory(clientTls.sslSocketFactory())
            test(PanelApi("https://127.0.0.1:${server.localPort}"))
        } finally {
            HttpsURLConnection.setDefaultSSLSocketFactory(original)
            server.close()
            worker.join(2000)
        }
    }

    @Test
    fun aCorruptSuccessReplyRemainsAnUnknownOutcome() {
        withTlsResponse("200 OK", "Content-Type: application/json") { api ->
            val error = assertThrows(IOException::class.java) { api.request("/api/v2/mobile/bootstrap") }
            assertTrue(error.message.orEmpty().contains("не подтверждён"))
        }
    }

    @Test
    fun neverFollowsDowngradeForApiOrPdf() {
        for (pdf in listOf(false, true)) {
            withTlsResponse("302 Found", "Location: http://127.0.0.1/") { api ->
                val error = assertThrows(ApiFailure::class.java) {
                    if (pdf) api.pdf("/file") else api.request("/api/v2/mobile/bootstrap")
                }
                assertEquals(302, error.status)
            }
        }
    }
}
