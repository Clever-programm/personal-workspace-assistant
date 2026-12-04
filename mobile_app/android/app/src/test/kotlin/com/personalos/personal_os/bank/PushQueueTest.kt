package com.personalos.personal_os.bank

import org.junit.Assert.assertEquals
import org.junit.Test
import java.nio.file.Files

class PushQueueTest {
    @Test
    fun duplicateAmountAndMerchantStaysOne() {
        val file = Files.createTempFile("pushes", ".json").toFile()
        val store = PushQueueStore(file)
        val parsed = ParsedPush("10.5", "Магнит")
        store.append(parsed, "2026-12-04T22:00:00+04:00")
        store.append(parsed, "2026-12-04T22:00:05+04:00")
        assertEquals(1, store.snapshot().size)
    }

    @Test
    fun jsonHasOnlyWebhookFields() {
        val body = bankPushJson(
            "00000000-0000-0000-0000-000000000001",
            "00000000-0000-0000-0000-000000000002",
            QueuedPush("id", "10.5", "Магнит \"у дома\"", "2026-12-04T22:00:00+04:00", 0, false),
        )
        assertEquals(
            "{\"account_id\":\"00000000-0000-0000-0000-000000000001\"," +
                "\"envelope_id\":\"00000000-0000-0000-0000-000000000002\"," +
                "\"amount\":\"10.5\"," +
                "\"merchant\":\"Магнит \\\"у дома\\\"\"," +
                "\"transacted_at\":\"2026-12-04T22:00:00+04:00\"," +
                "\"type\":\"expense\"}",
            body,
        )
    }
}
