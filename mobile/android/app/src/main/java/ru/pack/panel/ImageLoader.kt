package ru.pack.panel

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Handler
import android.os.Looper
import android.util.LruCache
import android.widget.ImageView
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

object ImageLoader {
    private val worker = Executors.newFixedThreadPool(2)
    private val main = Handler(Looper.getMainLooper())
    private val cache =
        object : LruCache<String, Bitmap>(8 * 1024 * 1024) {
            override fun sizeOf(key: String, value: Bitmap) = value.byteCount
        }

    fun load(url: String, view: ImageView) {
        if (!url.startsWith("https://")) return
        view.tag = url
        cache.get(url)?.let {
            view.setImageBitmap(it)
            return
        }
        worker.execute {
            try {
                val request = URL(url).openConnection() as HttpURLConnection
                request.connectTimeout = 5000
                request.readTimeout = 5000
                request.instanceFollowRedirects = false
                val data =
                    try {
                        if (request.responseCode != 200) return@execute
                        request.inputStream.use { input ->
                            val output = java.io.ByteArrayOutputStream()
                            val buffer = ByteArray(8192)
                            while (output.size() <= 2 * 1024 * 1024) {
                                val n = input.read(buffer)
                                if (n < 0) break
                                output.write(buffer, 0, n)
                            }
                            output.toByteArray()
                        }
                    } finally {
                        request.disconnect()
                    }
                if (data.size > 2 * 1024 * 1024) return@execute
                val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(data, 0, data.size, options)
                if (
                    options.outWidth !in 1..16000 ||
                        options.outHeight !in 1..16000 ||
                        options.outWidth.toLong() * options.outHeight > 40_000_000
                )
                    return@execute
                options.inJustDecodeBounds = false
                options.inSampleSize = 1
                while (
                    options.outWidth / options.inSampleSize > 512 ||
                        options.outHeight / options.inSampleSize > 512
                ) options.inSampleSize *= 2
                val bitmap =
                    BitmapFactory.decodeByteArray(data, 0, data.size, options) ?: return@execute
                cache.put(url, bitmap)
                main.post { if (view.tag == url) view.setImageBitmap(bitmap) }
            } catch (_: Exception) {
                /* An unavailable catalogue photo never blocks a scan. */
            }
        }
    }
}
