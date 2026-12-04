package com.personalos.personal_os.bank

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.TimeUnit

private const val PREFS = "personal_os_bank"
private const val WORK_NAME = "bank-push"
private const val QUEUE_NAME = "bank-push-queue.json"

fun queueFile(context: Context) = context.filesDir.resolve(QUEUE_NAME)

fun bankPrefs(context: Context) = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

fun kickBankPush(context: Context) {
    val request = OneTimeWorkRequestBuilder<BankPushWorker>()
        .setConstraints(
            Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build(),
        )
        .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 10, TimeUnit.SECONDS)
        .build()
    WorkManager.getInstance(context).enqueueUniqueWork(
        WORK_NAME,
        ExistingWorkPolicy.APPEND_OR_REPLACE,
        request,
    )
}

/**
 * Повторяет POST, пока нет сети или сервер отвечает 408/429/5xx.
 * 4xx кроме этих кодов помечает запись held и больше её не шлёт, чтобы не крутить битое тело.
 */
class BankPushWorker(
    context: Context,
    params: WorkerParameters,
) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val prefs = bankPrefs(applicationContext)
        val accountId = prefs.getString("account_id", "").orEmpty()
        val envelopeId = prefs.getString("envelope_id", "").orEmpty()
        val pushUrl = prefs.getString("push_url", "").orEmpty()
        val store = PushQueueStore(queueFile(applicationContext))
        val pending = store.snapshot()
        if (pending.isEmpty()) {
            return Result.success()
        }
        if (accountId.isBlank() || envelopeId.isBlank() || !pushUrl.startsWith("https://")) {
            return Result.retry()
        }
        val left = mutableListOf<QueuedPush>()
        for (item in pending) {
            if (item.held) {
                left.add(item)
                continue
            }
            when (val outcome = postPush(pushUrl, bankPushJson(accountId, envelopeId, item))) {
                PostOutcome.Sent -> Unit
                PostOutcome.Retry -> {
                    left.add(item.copy(attempts = item.attempts + 1))
                    left.addAll(pending.drop(pending.indexOf(item) + 1))
                    store.replace(left)
                    return Result.retry()
                }
                PostOutcome.Hold -> left.add(item.copy(attempts = item.attempts + 1, held = true))
            }
        }
        store.replace(left)
        return Result.success()
    }
}

internal enum class PostOutcome { Sent, Retry, Hold }

internal fun postPush(pushUrl: String, body: String): PostOutcome {
    val url = URL(pushUrl)
    if (url.protocol != "https") {
        return PostOutcome.Hold
    }
    val connection = (url.openConnection() as HttpURLConnection).apply {
        requestMethod = "POST"
        connectTimeout = 15_000
        readTimeout = 15_000
        doOutput = true
        setRequestProperty("Content-Type", "application/json")
    }
    try {
        connection.outputStream.use { stream -> stream.write(body.toByteArray(Charsets.UTF_8)) }
        val code = connection.responseCode
        return when {
            code in 200..299 -> PostOutcome.Sent
            code == 408 || code == 429 || code >= 500 -> PostOutcome.Retry
            else -> PostOutcome.Hold
        }
    } catch (_: IOException) {
        return PostOutcome.Retry
    } finally {
        connection.disconnect()
    }
}
