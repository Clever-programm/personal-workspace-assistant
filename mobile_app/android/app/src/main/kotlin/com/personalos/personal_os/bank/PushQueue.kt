package com.personalos.personal_os.bank

import java.io.File
import java.util.UUID

data class QueuedPush(
    val id: String,
    val amount: String,
    val merchant: String,
    val transactedAt: String,
    val attempts: Int,
    val held: Boolean,
)

/**
 * Локальная очередь. На сервер уходит только тело, которое уже принимает
 * POST /internal/bank-push: шесть полей, без лишних ключей.
 */
class PushQueueStore(private val file: File) {
    fun snapshot(): List<QueuedPush> {
        if (!file.exists()) {
            return emptyList()
        }
        return decodeQueue(file.readText())
    }

    fun append(parsed: ParsedPush, transactedAt: String) {
        val current = snapshot()
        val duplicate = current.any { it.amount == parsed.amount && it.merchant == parsed.merchant }
        if (duplicate) {
            return
        }
        replace(
            current + QueuedPush(
                id = UUID.randomUUID().toString(),
                amount = parsed.amount,
                merchant = parsed.merchant,
                transactedAt = transactedAt,
                attempts = 0,
                held = false,
            ),
        )
    }

    fun replace(items: List<QueuedPush>) {
        file.parentFile?.mkdirs()
        file.writeText(encodeQueue(items))
    }
}

internal fun encodeQueue(items: List<QueuedPush>): String {
    val rows = items.joinToString(",") { item ->
        buildString {
            append("{")
            append("\"id\":").append(jsonString(item.id)).append(",")
            append("\"amount\":").append(jsonString(item.amount)).append(",")
            append("\"merchant\":").append(jsonString(item.merchant)).append(",")
            append("\"transactedAt\":").append(jsonString(item.transactedAt)).append(",")
            append("\"attempts\":").append(item.attempts).append(",")
            append("\"held\":").append(item.held)
            append("}")
        }
    }
    return "{\"items\":[$rows]}"
}

internal fun decodeQueue(raw: String): List<QueuedPush> {
    val itemsKey = raw.indexOf("\"items\"")
    if (itemsKey < 0) {
        return emptyList()
    }
    val start = raw.indexOf('[', itemsKey)
    val end = raw.lastIndexOf(']')
    if (start < 0 || end <= start) {
        return emptyList()
    }
    val items = mutableListOf<QueuedPush>()
    for (objectText in topLevelObjects(raw.substring(start + 1, end))) {
        val fields = parseFlatObject(objectText) ?: continue
        val id = fields["id"] ?: continue
        val amount = fields["amount"] ?: continue
        val merchant = fields["merchant"] ?: continue
        val whenAt = fields["transactedAt"] ?: continue
        items.add(
            QueuedPush(
                id = id,
                amount = amount,
                merchant = merchant,
                transactedAt = whenAt,
                attempts = fields["attempts"]?.toIntOrNull() ?: 0,
                held = fields["held"] == "true",
            ),
        )
    }
    return items
}

fun bankPushJson(accountId: String, envelopeId: String, item: QueuedPush): String {
    return buildString {
        append("{")
        append("\"account_id\":").append(jsonString(accountId)).append(",")
        append("\"envelope_id\":").append(jsonString(envelopeId)).append(",")
        append("\"amount\":").append(jsonString(item.amount)).append(",")
        append("\"merchant\":").append(jsonString(item.merchant)).append(",")
        append("\"transacted_at\":").append(jsonString(item.transactedAt)).append(",")
        append("\"type\":\"expense\"")
        append("}")
    }
}

private fun topLevelObjects(body: String): List<String> {
    val found = mutableListOf<String>()
    var start = -1
    var depth = 0
    var inString = false
    var escaped = false
    for ((index, ch) in body.withIndex()) {
        if (inString) {
            if (escaped) {
                escaped = false
            } else if (ch == '\\') {
                escaped = true
            } else if (ch == '"') {
                inString = false
            }
            continue
        }
        when (ch) {
            '"' -> inString = true
            '{' -> {
                if (depth == 0) {
                    start = index
                }
                depth += 1
            }
            '}' -> {
                depth -= 1
                if (depth == 0 && start >= 0) {
                    found.add(body.substring(start, index + 1))
                    start = -1
                }
            }
        }
    }
    return found
}

private fun parseFlatObject(raw: String): Map<String, String>? {
    val text = raw.trim()
    if (!text.startsWith("{") || !text.endsWith("}")) {
        return null
    }
    val body = text.substring(1, text.length - 1)
    val fields = linkedMapOf<String, String>()
    var index = 0
    while (index < body.length) {
        while (index < body.length && body[index].isWhitespace()) {
            index += 1
        }
        if (index >= body.length) {
            break
        }
        if (body[index] == ',') {
            index += 1
            continue
        }
        val key = readJsonString(body, index) ?: return null
        index = key.second
        while (index < body.length && body[index] != ':') {
            index += 1
        }
        if (index >= body.length) {
            return null
        }
        index += 1
        while (index < body.length && body[index].isWhitespace()) {
            index += 1
        }
        if (index >= body.length) {
            return null
        }
        if (body[index] == '"') {
            val value = readJsonString(body, index) ?: return null
            fields[key.first] = value.first
            index = value.second
        } else {
            val tokenStart = index
            while (index < body.length && body[index] != ',' && !body[index].isWhitespace()) {
                index += 1
            }
            fields[key.first] = body.substring(tokenStart, index)
        }
    }
    return fields
}

private fun readJsonString(text: String, start: Int): Pair<String, Int>? {
    if (start >= text.length || text[start] != '"') {
        return null
    }
    val out = StringBuilder()
    var index = start + 1
    while (index < text.length) {
        val ch = text[index]
        if (ch == '\\') {
            if (index + 1 >= text.length) {
                return null
            }
            when (val escaped = text[index + 1]) {
                '\\' -> out.append('\\')
                '"' -> out.append('"')
                'n' -> out.append('\n')
                'r' -> out.append('\r')
                else -> out.append(escaped)
            }
            index += 2
            continue
        }
        if (ch == '"') {
            return out.toString() to (index + 1)
        }
        out.append(ch)
        index += 1
    }
    return null
}

private fun jsonString(value: String): String {
    val body = buildString {
        for (ch in value) {
            when (ch) {
                '\\' -> append("\\\\")
                '"' -> append("\\\"")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                else -> append(ch)
            }
        }
    }
    return "\"$body\""
}
