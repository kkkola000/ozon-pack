package ru.pack.panel

import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.util.AttributeSet
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnection
import android.widget.EditText
import androidx.core.content.ContextCompat
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction

object ScanCodec {
    fun decode(bytes: ByteArray?, length: Int, text: String?): String? {
        val value =
            if (bytes != null && bytes.isNotEmpty()) {
                if (length !in 1..bytes.size || length > 4096) return null
                val raw = bytes.copyOfRange(0, length)
                try {
                    Charsets.UTF_8.newDecoder()
                        .onMalformedInput(CodingErrorAction.REPORT)
                        .decode(ByteBuffer.wrap(raw))
                        .toString()
                } catch (_: Exception) {
                    String(raw, Charsets.ISO_8859_1)
                }
            } else text ?: return null
        return value.trimEnd('\r', '\n').takeIf { it.isNotEmpty() && it.length <= 4096 }
    }
}

/** A hardware scan field never creates an IME connection. Manual entry uses a separate dialog. */
@android.annotation.SuppressLint(
    "AppCompatCustomView"
) // The app uses platform Material widgets and its own styling.
class ScanField @JvmOverloads constructor(context: Context, attrs: AttributeSet? = null) :
    EditText(context, attrs) {
    init {
        showSoftInputOnFocus = false
        isSingleLine = true
        setSelectAllOnFocus(false)
    }

    override fun onCreateInputConnection(outAttrs: EditorInfo): InputConnection? = null
}

class UrovoScanner(private val activity: Activity, private val scan: (String, String) -> Unit) {
    private var manager: Any? = null
    private var oldOutput: Int? = null
    private var registered = false
    var nativeMode = false
        private set

    private val receiver =
        object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                try {
                    val bytes =
                        intent.getByteArrayExtra("barcode") ?: intent.getByteArrayExtra("barocode")
                    val code =
                        ScanCodec.decode(
                            bytes,
                            intent.getIntExtra("length", bytes?.size ?: 0),
                            intent.getStringExtra("barcode_string"),
                        )
                    if (code != null) scan(code, "urovo:" + intent.action)
                } catch (_: RuntimeException) {
                    /* A malformed vendor broadcast cannot become a scan. */
                }
            }
        }

    fun start() {
        if (registered) return
        val filter =
            IntentFilter("android.intent.ACTION_DECODE_DATA").apply {
                addAction("scanner_capture_image_result")
            }
        ContextCompat.registerReceiver(activity, receiver, filter, ContextCompat.RECEIVER_EXPORTED)
        registered = true
        try {
            val type = Class.forName("android.device.ScanManager")
            manager = type.getDeclaredConstructor().newInstance()
            oldOutput = type.getMethod("getOutputMode").invoke(manager) as? Int
            type.getMethod("openScanner").invoke(manager)
            nativeMode =
                type
                    .getMethod("switchOutputMode", Int::class.javaPrimitiveType)
                    .invoke(manager, 0) != false
        } catch (_: Exception) {
            nativeMode = false
        }
    }

    fun stop() {
        if (registered) {
            activity.unregisterReceiver(receiver)
            registered = false
        }
        try {
            oldOutput?.let {
                manager
                    ?.javaClass
                    ?.getMethod("switchOutputMode", Int::class.javaPrimitiveType)
                    ?.invoke(manager, it)
            }
        } catch (_: Exception) {
            /* Do not close the hardware scanner used by another foreground app. */
        }
        manager = null
        oldOutput = null
        nativeMode = false
    }
}
