package com.personalos.personal_os.bank

import android.app.Notification
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import java.time.OffsetDateTime

class BankNotificationListener : NotificationListenerService() {
    override fun onNotificationPosted(sbn: StatusBarNotification) {
        if (sbn.packageName !in BankPackages.allowed) {
            return
        }
        val extras = sbn.notification.extras
        val text = listOf(
            extras.getCharSequence(Notification.EXTRA_TITLE),
            extras.getCharSequence(Notification.EXTRA_TEXT),
            extras.getCharSequence(Notification.EXTRA_BIG_TEXT),
        ).mapNotNull { it?.toString() }.joinToString("\n")
        val parsed = parseBankText(text) ?: return
        PushQueueStore(queueFile(this)).append(parsed, OffsetDateTime.now().toString())
        kickBankPush(this)
    }
}
