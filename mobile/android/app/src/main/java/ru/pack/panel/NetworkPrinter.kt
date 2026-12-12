package ru.pack.panel

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.pdf.PdfRenderer
import android.os.ParcelFileDescriptor
import java.io.ByteArrayOutputStream
import java.io.File
import java.net.InetSocketAddress
import java.net.Socket
import java.util.Timer
import java.util.TimerTask
import kotlin.math.roundToInt
import org.json.JSONObject

class NetworkPrinter(private val context: Context, private val vault: Vault) {
    private fun config() =
        vault.get("printer")
            ?: json(
                "port" to 9100,
                "gap" to 2.0,
                "width" to 58.0,
                "height" to 40.0,
                "automatic" to true,
            )

    fun configured() = config().text("host").isNotBlank()

    fun automatic() = configured() && config().optBoolean("automatic", true)

    private fun connect(): Socket {
        val settings = config()
        val host = settings.text("host").trim()
        val port = settings.optInt("port", 9100)
        require(
            host.isNotEmpty() &&
                !host.contains('/') &&
                !host.contains(':') &&
                host.length <= 253 &&
                port in 1..65535
        ) {
            "Укажите IP принтера и корректный порт"
        }
        return Socket().apply {
            soTimeout = 10000
            tcpNoDelay = true
            connect(InetSocketAddress(host, port), 4000)
        }
    }

    private fun raster(bitmap: Bitmap): ByteArray =
        Tspl.bitmap(bitmap.width, bitmap.height) { x, y ->
            val c = bitmap.getPixel(x, y)
            Color.red(c) * 299 + Color.green(c) * 587 + Color.blue(c) * 114 < 128000
        }

    internal fun document(pdf: ByteArray, profile: JSONObject): ByteArray {
        val file = File.createTempFile("print-", ".pdf", context.cacheDir)
        try {
            file.writeBytes(pdf)
            ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY).use { descriptor ->
                PdfRenderer(descriptor).use { renderer ->
                    require(renderer.pageCount in 1..100) { "Слишком много страниц для печати" }
                    val out = ByteArrayOutputStream()
                    for (index in 0 until renderer.pageCount) renderer.openPage(index).use { page ->
                        val width = profile.optDouble("width", page.width * 25.4 / 72)
                        val height = profile.optDouble("height", page.height * 25.4 / 72)
                        require(width <= 108 && height <= 300) {
                            "XP-420B печатает этикетки до 108 мм. Для акта А4 используйте PDF"
                        }
                        require(
                            kotlin.math.abs(page.width * 25.4 / 72 - width) < 1.0 &&
                                kotlin.math.abs(
                                    page.height * 25.4 / 72 - height - profile.optDouble("gap", 0.0)
                                ) < 1.0
                        ) {
                            "Размер PDF не соответствует профилю бумаги. Проверьте настройки печати панели"
                        }
                        val bitmap =
                            Bitmap.createBitmap(
                                (width * 8).roundToInt(),
                                (height * 8).roundToInt(),
                                Bitmap.Config.ARGB_8888,
                            )
                        bitmap.eraseColor(Color.WHITE)
                        // The server PDF may include a blank bottom strip for a desktop driver.
                        // Keep its physical scale and crop that strip; TSPL controls the actual
                        // gap.
                        val matrix =
                            Matrix().apply {
                                setScale((8 * 25.4 / 72).toFloat(), (8 * 25.4 / 72).toFloat())
                            }
                        page.render(bitmap, null, matrix, PdfRenderer.Page.RENDER_MODE_FOR_PRINT)
                        try {
                            out.write(
                                Tspl.page(
                                    width,
                                    height,
                                    config().optDouble("gap", 2.0),
                                    bitmap.width,
                                    bitmap.height,
                                    raster(bitmap),
                                )
                            )
                        } finally {
                            bitmap.recycle()
                        }
                        require(out.size() <= 16 * 1024 * 1024) {
                            "Файл слишком большой для отправки принтеру"
                        }
                    }
                    return out.toByteArray()
                }
            }
        } finally {
            file.delete()
        }
    }

    private fun send(socket: Socket, bytes: ByteArray) {
        val timer = Timer(true)
        timer.schedule(
            object : TimerTask() {
                override fun run() {
                    try {
                        socket.close()
                    } catch (_: Exception) {}
                }
            },
            15000,
        )
        try {
            socket.getOutputStream().write(bytes)
            socket.getOutputStream().flush()
        } finally {
            timer.cancel()
        }
    }

    /** A durable receipt is saved before the first byte; dispatch permission is used once. */
    fun deliver(api: PanelApi, scope: String, job: JSONObject): String {
        val id = job.text("id")
        val key = "print:$scope:$id"
        val old = vault.get(key)
        if (old != null) {
            if (old.text("state") == "sent" && old.text("delivery_token").isNotEmpty()) {
                api.request(
                    "/api/v2/printing/jobs/$id/finish",
                    json("delivery_token" to old.text("delivery_token"), "state" to "submitted"),
                )
                return "Стикер уже отправлен на принтер"
            }
            return "Результат предыдущей печати не подтверждён. Проверьте этикетку; повторите вручную при необходимости"
        }
        if (job.text("state") != "prepared") return "Печать уже обработана: ${job.text("state") }"
        require(job.text("format") != "html") { "Для документов А4 используйте сохранение PDF" }
        val bytes = document(api.pdf(job.text("url")), job.obj("profile"))
        var delivery = ""
        var authorized = false
        var socket: Socket? = null
        try {
            socket = connect()
            vault.put(
                key,
                json("state" to "authorizing", "dispatch_token" to job.text("dispatch_token")),
            )
            authorized = true
            val permission =
                api.request(
                    "/api/v2/printing/jobs/$id/start",
                    json("dispatch_token" to job.text("dispatch_token")),
                )
            if (!permission.optBoolean("dispatch"))
                return "Печать уже обработана: ${permission.text("state") }"
            delivery = permission.text("delivery_token")
            // A malformed permission must never release physical bytes to the printer.
            java.util.UUID.fromString(delivery)
            vault.put(key, json("state" to "sending", "delivery_token" to delivery))
            send(socket, bytes)
            vault.put(key, json("state" to "sent", "delivery_token" to delivery))
            api.request(
                "/api/v2/printing/jobs/$id/finish",
                json("delivery_token" to delivery, "state" to "submitted"),
            )
            return "Отправлено на XP-420B"
        } catch (error: Exception) {
            val sent = vault.get(key)?.text("state") == "sent"
            if (!sent) {
                try {
                    if (authorized)
                        vault.put(key, json("state" to "uncertain", "delivery_token" to delivery))
                    api.request(
                        "/api/v2/printing/jobs/$id/finish",
                        json(
                            "delivery_token" to delivery.ifEmpty { job.text("dispatch_token") },
                            "state" to if (authorized) "uncertain" else "failed",
                        ),
                    )
                } catch (_: Exception) {
                    /* Reconciliation cannot cause another physical send. */
                }
            }
            throw IllegalStateException(
                if (authorized)
                    "Результат печати не подтверждён. Проверьте принтер; автоматического повтора не будет"
                else error.message ?: "Принтер недоступен",
                error,
            )
        } finally {
            try {
                socket?.close()
            } catch (_: Exception) {}
        }
    }

    fun test() {
        val settings = config()
        val width = settings.optDouble("width", 58.0)
        val height = settings.optDouble("height", 40.0)
        val bitmap =
            Bitmap.createBitmap(
                (width * 8).roundToInt(),
                (height * 8).roundToInt(),
                Bitmap.Config.ARGB_8888,
            )
        try {
            val canvas = Canvas(bitmap)
            canvas.drawColor(Color.WHITE)
            val paint =
                Paint(Paint.ANTI_ALIAS_FLAG).apply {
                    color = Color.BLACK
                    textSize = 26f
                }
            canvas.drawText("PACK · XP-420B", 16f, 40f, paint)
            paint.textSize = 20f
            canvas.drawText("Тест прямой печати", 16f, 75f, paint)
            canvas.drawText("${width} × $height мм", 16f, 110f, paint)
            paint.style = Paint.Style.STROKE
            paint.strokeWidth = 2f
            canvas.drawRect(8f, 8f, bitmap.width - 8f, bitmap.height - 8f, paint)
            val bytes =
                Tspl.page(
                    width,
                    height,
                    settings.optDouble("gap", 2.0),
                    bitmap.width,
                    bitmap.height,
                    raster(bitmap),
                )
            connect().use { send(it, bytes) }
        } finally {
            bitmap.recycle()
        }
    }
}
