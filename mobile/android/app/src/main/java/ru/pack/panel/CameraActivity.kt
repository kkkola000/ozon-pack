package ru.pack.panel

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.view.Gravity
import android.widget.Button
import android.widget.FrameLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import com.google.mlkit.vision.barcode.BarcodeScannerOptions
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.common.InputImage
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class CameraActivity : ComponentActivity() {
    private val executor = Executors.newSingleThreadExecutor()
    private val handling = AtomicBoolean(false)
    private val finished = AtomicBoolean(false)
    private val decoder =
        BarcodeScanning.getClient(
            BarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_ALL_FORMATS).build()
        )
    private lateinit var preview: PreviewView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = FrameLayout(this)
        preview = PreviewView(this)
        root.addView(preview)
        val help =
            TextView(this).apply {
                text = "Поместите код в центр кадра"
                textSize = 18f
                setTextColor(-1)
                setBackgroundColor(0x99000000.toInt())
                setPadding(20, 20, 20, 20)
                gravity = Gravity.CENTER
            }
        root.addView(help, FrameLayout.LayoutParams(-1, -2, Gravity.TOP))
        root.addView(
            Button(this).apply {
                text = "Отмена"
                setOnClickListener { finish() }
            },
            FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM),
        )
        setContentView(root)
        if (
            ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) ==
                PackageManager.PERMISSION_GRANTED
        )
            startCamera()
        else requestPermissions(arrayOf(Manifest.permission.CAMERA), 10)
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 10 && grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED)
            startCamera()
        else finish()
    }

    @androidx.annotation.OptIn(androidx.camera.core.ExperimentalGetImage::class)
    private fun startCamera() {
        val future = ProcessCameraProvider.getInstance(this)
        future.addListener(
            {
                try {
                    val provider = future.get()
                    val surface =
                        Preview.Builder().build().apply {
                            setSurfaceProvider(preview.surfaceProvider)
                        }
                    val analysis =
                        ImageAnalysis.Builder()
                            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                            .build()
                    analysis.setAnalyzer(executor) { frame ->
                        val image = frame.image
                        if (
                            image == null || finished.get() || !handling.compareAndSet(false, true)
                        ) {
                            frame.close()
                            return@setAnalyzer
                        }
                        decoder
                            .process(
                                InputImage.fromMediaImage(image, frame.imageInfo.rotationDegrees)
                            )
                            .addOnSuccessListener { codes ->
                                val code =
                                    codes.firstOrNull { it.rawBytes != null || it.rawValue != null }
                                val raw =
                                    code?.let {
                                        ScanCodec.decode(
                                            it.rawBytes,
                                            it.rawBytes?.size ?: 0,
                                            it.rawValue,
                                        )
                                    }
                                if (raw != null && finished.compareAndSet(false, true)) {
                                    setResult(RESULT_OK, Intent().putExtra("code", raw))
                                    finish()
                                }
                            }
                            .addOnCompleteListener {
                                frame.close()
                                handling.set(false)
                            }
                    }
                    provider.unbindAll()
                    provider.bindToLifecycle(
                        this,
                        CameraSelector.DEFAULT_BACK_CAMERA,
                        surface,
                        analysis,
                    )
                } catch (_: Exception) {
                    android.widget.Toast.makeText(
                            this,
                            "Камера недоступна",
                            android.widget.Toast.LENGTH_LONG,
                        )
                        .show()
                    finish()
                }
            },
            ContextCompat.getMainExecutor(this),
        )
    }

    override fun onDestroy() {
        finished.set(true)
        decoder.close()
        executor.shutdown()
        super.onDestroy()
    }
}
