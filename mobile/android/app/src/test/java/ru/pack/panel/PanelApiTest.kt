package ru.pack.panel

import java.io.IOException
import java.net.ServerSocket
import kotlin.concurrent.thread
import org.junit.Assert.*
import org.junit.Test

class PanelApiTest {
    @Test
    fun refusesCredentialsAndPathsInServerConfiguration() {
        for (value in
            listOf(
                "file:///tmp/panel",
                "https://user:password@example.com",
                "https://example.com/pack",
                "https://example.com?token=1",
            )) {
            try {
                PanelApi.normalize(value)
                fail(value)
            } catch (_: IllegalArgumentException) {}
        }
        assertEquals("http://192.168.1.2:8001", PanelApi.normalize("http://192.168.1.2:8001/"))
    }

    @Test
    fun aCorruptSuccessReplyRemainsAnUnknownOutcome() {
        val server = ServerSocket(0)
        val worker = thread {
            server.accept().use { socket ->
                val input = socket.getInputStream().bufferedReader()
                while (input.readLine()?.isNotEmpty() == true) {}
                val body = "not-json"
                socket
                    .getOutputStream()
                    .write(
                        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${body.length}\r\nConnection: close\r\n\r\n$body"
                            .toByteArray()
                    )
            }
        }
        try {
            PanelApi("http://127.0.0.1:${server.localPort}").request("/api/v2/mobile/bootstrap")
            fail("A malformed acknowledgement must not clear the pending command")
        } catch (_: IOException) {} finally {
            server.close()
            worker.join(2000)
        }
    }
}
