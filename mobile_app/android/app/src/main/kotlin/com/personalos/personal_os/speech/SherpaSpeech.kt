package com.personalos.personal_os.speech

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.GeneratedAudio
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.OfflineTtsConfig
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsVitsModelConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineRecognizer
import com.k2fsa.sherpa.onnx.OnlineRecognizerConfig
import com.k2fsa.sherpa.onnx.OnlineStream
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig
import com.k2fsa.sherpa.onnx.SileroVadModelConfig
import com.k2fsa.sherpa.onnx.Vad
import com.k2fsa.sherpa.onnx.VadModelConfig
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Локальные STT и TTS. Аудио на сервер не уходит.
 * Сначала QNN (Hexagon на SM8850), затем XNNPACK. Другого провайдера нет.
 * Имена файлов модели спека не задаёт: это обычный набор sherpa-onnx.
 */
class SherpaSpeech(private val modelDir: File) {
    private var recognizer: OnlineRecognizer? = null
    private var vad: Vad? = null
    private var tts: OfflineTts? = null
    private var activeProvider: String? = null
    private val micRunning = AtomicBoolean(false)
    private var micThread: Thread? = null
    private val speakLock = Any()

    fun init(): String {
        val missing = REQUIRED.filter { !modelDir.resolve(it).isFile }
        if (missing.isNotEmpty()) {
            throw IllegalStateException("Нет файлов модели: ${missing.joinToString()}")
        }
        var last: Throwable? = null
        for (provider in PROVIDERS) {
            try {
                recognizer = buildRecognizer(provider)
                vad = buildVad(provider)
                tts = buildTts(provider)
                activeProvider = provider
                return provider
            } catch (error: Throwable) {
                last = error
                closeModels()
            }
        }
        throw IllegalStateException("QNN и XNNPACK не поднялись", last)
    }

    fun provider(): String? = activeProvider

    fun startMic(onPartial: (String) -> Unit, onFinal: (String) -> Unit) {
        val online = recognizer ?: throw IllegalStateException("Речь не инициализирована")
        val voice = vad ?: throw IllegalStateException("VAD не инициализирован")
        if (!micRunning.compareAndSet(false, true)) {
            return
        }
        micThread = Thread {
            val stream = online.createStream()
            val min = AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            val record = AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                maxOf(min, SAMPLE_RATE),
            )
            val shorts = ShortArray(320)
            try {
                record.startRecording()
                while (micRunning.get()) {
                    val read = record.read(shorts, 0, shorts.size)
                    if (read <= 0) {
                        continue
                    }
                    val floats = FloatArray(read) { index -> shorts[index] / 32768.0f }
                    stream.acceptWaveform(floats, SAMPLE_RATE)
                    voice.acceptWaveform(floats)
                    decodeReady(online, stream, onPartial)
                    if (!voice.empty() || online.isEndpoint(stream)) {
                        while (!voice.empty()) {
                            voice.pop()
                        }
                        emitFinal(online, stream, onFinal)
                    }
                }
                stream.inputFinished()
                decodeReady(online, stream, onPartial)
                emitFinal(online, stream, onFinal)
            } finally {
                micRunning.set(false)
                record.stop()
                record.release()
            }
        }
        micThread?.start()
    }

    fun stopMic() {
        micRunning.set(false)
        micThread?.join(1500)
        micThread = null
    }

    fun speak(text: String) {
        val engine = tts ?: throw IllegalStateException("TTS не инициализирован")
        val spoken = text.trim()
        if (spoken.isEmpty()) {
            return
        }
        synchronized(speakLock) {
            play(engine.generate(text = spoken, sid = 0, speed = 1.0f))
        }
    }

    private fun decodeReady(online: OnlineRecognizer, stream: OnlineStream, onPartial: (String) -> Unit) {
        while (online.isReady(stream)) {
            online.decode(stream)
        }
        val partial = online.getResult(stream).text.trim()
        if (partial.isNotEmpty()) {
            onPartial(partial)
        }
    }

    private fun emitFinal(online: OnlineRecognizer, stream: OnlineStream, onFinal: (String) -> Unit) {
        val text = online.getResult(stream).text.trim()
        online.reset(stream)
        if (text.isNotEmpty()) {
            onFinal(text)
        }
    }

    private fun play(audio: GeneratedAudio) {
        if (audio.samples.isEmpty()) {
            return
        }
        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build(),
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_FLOAT)
                    .setSampleRate(audio.sampleRate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build(),
            )
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setBufferSizeInBytes(maxOf(audio.samples.size, audio.sampleRate) * 4)
            .build()
        track.play()
        track.write(audio.samples, 0, audio.samples.size, AudioTrack.WRITE_BLOCKING)
        track.stop()
        track.release()
    }

    private fun buildRecognizer(provider: String): OnlineRecognizer {
        return OnlineRecognizer(
            null,
            OnlineRecognizerConfig(
                featConfig = FeatureConfig(sampleRate = SAMPLE_RATE, featureDim = 80),
                modelConfig = OnlineModelConfig(
                    transducer = OnlineTransducerModelConfig(
                        encoder = modelFile("encoder.onnx"),
                        decoder = modelFile("decoder.onnx"),
                        joiner = modelFile("joiner.onnx"),
                    ),
                    tokens = modelFile("tokens.txt"),
                    numThreads = 2,
                    provider = provider,
                    modelType = "zipformer2",
                ),
                enableEndpoint = true,
            ),
        )
    }

    private fun buildVad(provider: String): Vad {
        return Vad(
            null,
            VadModelConfig(
                sileroVadModelConfig = SileroVadModelConfig(
                    model = modelFile("silero_vad.onnx"),
                    threshold = 0.5f,
                    minSilenceDuration = 0.5f,
                    minSpeechDuration = 0.25f,
                    windowSize = 512,
                ),
                sampleRate = SAMPLE_RATE,
                numThreads = 1,
                provider = provider,
            ),
        )
    }

    private fun buildTts(provider: String): OfflineTts {
        return OfflineTts(
            null,
            OfflineTtsConfig(
                model = OfflineTtsModelConfig(
                    vits = OfflineTtsVitsModelConfig(
                        model = modelFile("vits-ru.onnx"),
                        tokens = modelFile("vits-tokens.txt"),
                        dataDir = "",
                    ),
                    numThreads = 2,
                    provider = provider,
                ),
                maxNumSentences = 1,
            ),
        )
    }

    private fun modelFile(name: String): String = modelDir.resolve(name).absolutePath

    private fun closeModels() {
        recognizer = null
        vad = null
        tts = null
        activeProvider = null
    }

    companion object {
        const val SAMPLE_RATE = 16000
        val PROVIDERS: List<String> = listOf("qnn", "xnnpack")
        val REQUIRED: List<String> = listOf(
            "encoder.onnx",
            "decoder.onnx",
            "joiner.onnx",
            "tokens.txt",
            "silero_vad.onnx",
            "vits-ru.onnx",
            "vits-tokens.txt",
        )
    }
}
