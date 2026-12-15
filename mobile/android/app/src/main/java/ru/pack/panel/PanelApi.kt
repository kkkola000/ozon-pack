package ru.pack.panel

import java.io.ByteArrayOutputStream
import java.net.URI
import java.net.URL
import javax.net.ssl.HttpsURLConnection
import org.json.JSONObject

class ApiFailure(val status: Int, val body: JSONObject) :
    Exception(body.text("detail", body.text("message", "Ошибка панели: $status")))

class PanelApi(base: String, var token: String = "", var csrf: String = "") {
    val base: String = normalize(base)

    companion object {
        fun normalize(value: String): String {
            val hint = "Укажите HTTPS-адрес панели, например https://panel.example.ru или https://IP"
            val uri = try {
                URI(value.trim())
            } catch (_: java.net.URISyntaxException) {
                throw IllegalArgumentException(hint)
            }
            require(
                uri.scheme.equals("https", ignoreCase = true) &&
                    !uri.host.isNullOrBlank() &&
                    uri.rawUserInfo == null &&
                    uri.rawQuery == null &&
                    uri.rawFragment == null &&
                    (uri.rawPath.isNullOrEmpty() || uri.rawPath == "/") &&
                    (uri.port == -1 || uri.port in 1..65535) &&
                    !uri.rawAuthority.endsWith(':')
            ) { hint }
            return "https://${uri.rawAuthority}"
        }
    }

    private fun connection(path: String, method: String): HttpsURLConnection {
        require(
            path.startsWith('/') &&
                !path.startsWith("//") &&
                !path.contains('\r') &&
                !path.contains('\n')
        )
        val url = URL(base + path)
        return (url.openConnection() as HttpsURLConnection).apply {
            requestMethod = method
            connectTimeout = 10000
            readTimeout = 25000
            instanceFollowRedirects = false
            setRequestProperty("Accept", "application/json")
            setRequestProperty("User-Agent", "PackAndroid/${BuildConfig.VERSION_NAME}")
            if (token.isNotEmpty()) setRequestProperty("Cookie", "pack_v2_session=$token")
            if (method != "GET") {
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("X-CSRF-Token", csrf)
            }
        }
    }

    fun request(path: String, body: JSONObject? = null): JSONObject {
        val c = connection(path, if (body == null) "GET" else "POST")
        try {
            if (body != null) {
                val bytes = body.toString().toByteArray(Charsets.UTF_8)
                c.doOutput = true
                // Streaming disables HttpsURLConnection's implicit POST replay after an EOF.
                c.setFixedLengthStreamingMode(bytes.size)
                c.outputStream.use { it.write(bytes) }
            }
            val status = c.responseCode
            if (status !in 100..599) throw java.io.IOException("Ответ панели не подтверждён")
            val stream = if (status in 200..299) c.inputStream else c.errorStream
            val text =
                stream?.use { it.readBytesLimited(8 * 1024 * 1024).toString(Charsets.UTF_8) } ?: ""
            val result =
                try {
                    when (val decoded = org.json.JSONTokener(text).nextValue()) {
                        is JSONObject -> decoded
                        is org.json.JSONArray ->
                            if (body == null) json("items" to decoded)
                            else throw IllegalArgumentException()
                        else -> throw IllegalArgumentException()
                    }
                } catch (_: Exception) {
                    if (status in 200..299)
                        throw java.io.IOException(
                            "Ответ панели не подтверждён. Повторите прежний запрос"
                        )
                    json(
                        "detail" to
                            if (status == 404)
                                "Обновите панель до версии с поддержкой приложения Android"
                            else "Сервер вернул нечитаемый ответ"
                    )
                }
            if (status in 200..299 && c.contentType?.startsWith("application/json") != true)
                throw java.io.IOException("Ответ панели не подтверждён")
            if (status !in 200..299) throw ApiFailure(status, result)
            return result
        } finally {
            c.disconnect()
        }
    }

    fun pdf(path: String): ByteArray {
        val c = connection(path, "GET")
        try {
            val status = c.responseCode
            if (status !in 200..299)
                throw ApiFailure(status, json("detail" to "Не удалось получить PDF: $status"))
            val bytes = c.inputStream.use { it.readBytesLimited(16 * 1024 * 1024) }
            require(
                c.contentType?.startsWith("application/pdf") == true &&
                    bytes.size > 5 &&
                    bytes.copyOfRange(0, 5).toString(Charsets.US_ASCII) == "%PDF-"
            ) {
                "Панель не вернула корректный PDF"
            }
            return bytes
        } finally {
            c.disconnect()
        }
    }
}

private fun java.io.InputStream.readBytesLimited(limit: Int): ByteArray {
    val out = ByteArrayOutputStream()
    val buffer = ByteArray(8192)
    while (true) {
        val count = read(buffer)
        if (count < 0) break
        require(out.size() + count <= limit) { "Ответ превышает допустимый размер" }
        out.write(buffer, 0, count)
    }
    return out.toByteArray()
}
