package com.k2fsa.sherpa.onnx

import android.content.res.AssetManager

/**
 * Заглушка только для сборки, пока в android/app/libs нет sherpa-onnx.aar.
 * Имена и конструкторы повторяют Kotlin API sherpa-onnx. На устройстве без AAR
 * init бросает исключение, и движок переходит к следующему провайдеру, затем сдаётся.
 */
class FeatureConfig(
    val sampleRate: Int = 16000,
    val featureDim: Int = 80,
)

class OnlineTransducerModelConfig(
    val encoder: String = "",
    val decoder: String = "",
    val joiner: String = "",
)

class OnlineModelConfig(
    val transducer: OnlineTransducerModelConfig = OnlineTransducerModelConfig(),
    val tokens: String = "",
    val numThreads: Int = 1,
    val provider: String = "cpu",
    val modelType: String = "",
)

class OnlineRecognizerConfig(
    val featConfig: FeatureConfig = FeatureConfig(),
    val modelConfig: OnlineModelConfig,
    val enableEndpoint: Boolean = true,
)

class OnlineRecognizerResult(val text: String = "")

class OnlineStream {
    fun acceptWaveform(samples: FloatArray, sampleRate: Int) = Unit

    fun inputFinished() = Unit
}

class OnlineRecognizer(
    @Suppress("UNUSED_PARAMETER") assetManager: AssetManager?,
    @Suppress("UNUSED_PARAMETER") config: OnlineRecognizerConfig,
) {
    init {
        missing()
    }

    fun createStream(): OnlineStream = OnlineStream()

    fun isReady(@Suppress("UNUSED_PARAMETER") stream: OnlineStream): Boolean = false

    fun decode(@Suppress("UNUSED_PARAMETER") stream: OnlineStream) = Unit

    fun getResult(@Suppress("UNUSED_PARAMETER") stream: OnlineStream) = OnlineRecognizerResult()

    fun isEndpoint(@Suppress("UNUSED_PARAMETER") stream: OnlineStream): Boolean = false

    fun reset(@Suppress("UNUSED_PARAMETER") stream: OnlineStream) = Unit
}

class SileroVadModelConfig(
    val model: String = "",
    val threshold: Float = 0.5f,
    val minSilenceDuration: Float = 0.5f,
    val minSpeechDuration: Float = 0.25f,
    val windowSize: Int = 512,
)

class VadModelConfig(
    val sileroVadModelConfig: SileroVadModelConfig = SileroVadModelConfig(),
    val sampleRate: Int = 16000,
    val numThreads: Int = 1,
    val provider: String = "cpu",
)

class SpeechSegment(val samples: FloatArray = FloatArray(0))

class Vad(
    @Suppress("UNUSED_PARAMETER") assetManager: AssetManager?,
    @Suppress("UNUSED_PARAMETER") config: VadModelConfig,
) {
    init {
        missing()
    }

    fun acceptWaveform(@Suppress("UNUSED_PARAMETER") samples: FloatArray) = Unit

    fun empty(): Boolean = true

    fun pop() = Unit
}

class OfflineTtsVitsModelConfig(
    val model: String = "",
    val tokens: String = "",
    val dataDir: String = "",
)

class OfflineTtsModelConfig(
    val vits: OfflineTtsVitsModelConfig = OfflineTtsVitsModelConfig(),
    val numThreads: Int = 1,
    val provider: String = "cpu",
)

class OfflineTtsConfig(
    val model: OfflineTtsModelConfig = OfflineTtsModelConfig(),
    val maxNumSentences: Int = 1,
)

class GeneratedAudio(val samples: FloatArray, val sampleRate: Int)

class OfflineTts(
    @Suppress("UNUSED_PARAMETER") assetManager: AssetManager?,
    @Suppress("UNUSED_PARAMETER") config: OfflineTtsConfig,
) {
    init {
        missing()
    }

    fun generate(
        @Suppress("UNUSED_PARAMETER") text: String,
        @Suppress("UNUSED_PARAMETER") sid: Int,
        @Suppress("UNUSED_PARAMETER") speed: Float,
    ): GeneratedAudio = GeneratedAudio(FloatArray(0), 16000)
}

private fun missing(): Nothing {
    throw IllegalStateException("sherpa-onnx.aar is not in android/app/libs")
}
