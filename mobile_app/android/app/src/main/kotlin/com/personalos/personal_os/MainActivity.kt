package com.personalos.personal_os

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.provider.Settings
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import io.flutter.plugin.common.MethodChannel.Result
import com.personalos.personal_os.bank.PushQueueStore
import com.personalos.personal_os.bank.bankPrefs
import com.personalos.personal_os.bank.kickBankPush
import com.personalos.personal_os.bank.queueFile
import com.personalos.personal_os.speech.SherpaSpeech
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel
import java.util.concurrent.Executors

class MainActivity : FlutterActivity() {
    private val worker = Executors.newSingleThreadExecutor()
    private var speech: SherpaSpeech? = null
    private var events: EventChannel.EventSink? = null
    private var micResult: Result? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        EventChannel(flutterEngine.dartExecutor.binaryMessenger, SPEECH_EVENTS).setStreamHandler(
            object : EventChannel.StreamHandler {
                override fun onListen(arguments: Any?, sink: EventChannel.EventSink) {
                    events = sink
                }

                override fun onCancel(arguments: Any?) {
                    events = null
                }
            },
        )
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, SPEECH).setMethodCallHandler { call, result ->
            when (call.method) {
                "requestMic" -> {
                    if (
                        ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
                        PackageManager.PERMISSION_GRANTED
                    ) {
                        result.success(true)
                    } else {
                        micResult = result
                        ActivityCompat.requestPermissions(
                            this,
                            arrayOf(Manifest.permission.RECORD_AUDIO),
                            MIC_REQUEST,
                        )
                    }
                }
                "init" -> worker.execute {
                    try {
                        val engine = SherpaSpeech(filesDir.resolve("sherpa"))
                        val provider = engine.init()
                        speech = engine
                        runOnUiThread { result.success(provider) }
                    } catch (error: Throwable) {
                        runOnUiThread { result.error("speech", error.message, null) }
                    }
                }
                "startPtt" -> worker.execute {
                    try {
                        val engine = speech ?: throw IllegalStateException("Речь не инициализирована")
                        engine.startMic(
                            onPartial = { text -> emit("partial", text) },
                            onFinal = { text -> emit("final", text) },
                        )
                        runOnUiThread { result.success(null) }
                    } catch (error: Throwable) {
                        runOnUiThread { result.error("speech", error.message, null) }
                    }
                }
                "stopPtt" -> worker.execute {
                    speech?.stopMic()
                    runOnUiThread { result.success(null) }
                }
                "speak" -> worker.execute {
                    try {
                        val text = call.argument<String>("text").orEmpty()
                        val engine = speech ?: throw IllegalStateException("Речь не инициализирована")
                        engine.speak(text)
                        runOnUiThread { result.success(null) }
                    } catch (error: Throwable) {
                        runOnUiThread { result.error("tts", error.message, null) }
                    }
                }
                else -> result.notImplemented()
            }
        }
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, BANK).setMethodCallHandler { call, result ->
            when (call.method) {
                "setTargets" -> {
                    bankPrefs(this).edit()
                        .putString("account_id", call.argument<String>("accountId").orEmpty())
                        .putString("envelope_id", call.argument<String>("envelopeId").orEmpty())
                        .putString("push_url", call.argument<String>("pushUrl").orEmpty())
                        .apply()
                    kickBankPush(this)
                    result.success(null)
                }
                "pendingCount" -> {
                    val count = PushQueueStore(queueFile(this)).snapshot().count { !it.held }
                    result.success(count)
                }
                "openListenerSettings" -> {
                    startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == MIC_REQUEST) {
            val granted = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
            micResult?.success(granted)
            micResult = null
        }
    }

    private fun emit(kind: String, text: String) {
        runOnUiThread { events?.success(mapOf("kind" to kind, "text" to text)) }
    }

    companion object {
        const val SPEECH = "personal_os/speech"
        const val SPEECH_EVENTS = "personal_os/speech_events"
        const val BANK = "personal_os/bank"
        const val MIC_REQUEST = 41
    }
}
