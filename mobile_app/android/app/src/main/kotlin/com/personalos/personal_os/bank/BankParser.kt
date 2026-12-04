package com.personalos.personal_os.bank

import java.math.BigDecimal

data class ParsedPush(val amount: String, val merchant: String)

private val amountRegex = Regex(
    """(?<amount>\d{1,3}(?:[ \u00A0]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(?:₽|руб(?:\.|лей|ля|ль)?|RUB|RUR)""",
    RegexOption.IGNORE_CASE,
)

private val explicitMerchant = Regex(
    """(?:^|[\s.])(?:в|магазин|merchant)\s*[:\-]?\s*(?<name>[^\n.]{2,80})""",
    RegexOption.IGNORE_CASE,
)

private val currencyPrefix = Regex(
    """^(?:₽|руб(?:\.|лей|ля|ль)?|RUB|RUR)\s*""",
    RegexOption.IGNORE_CASE,
)

fun parseBankText(text: String): ParsedPush? {
    val match = amountRegex.find(text) ?: return null
    val raw = match.groups["amount"]?.value ?: return null
    val amount = normalizeAmount(raw) ?: return null
    val merchant = merchantFrom(text, match.range.last + 1) ?: return null
    return ParsedPush(amount, merchant)
}

fun normalizeAmount(raw: String): String? {
    val cleaned = raw.replace('\u00A0', ' ').replace(" ", "").replace(',', '.')
    val value = cleaned.toBigDecimalOrNull() ?: return null
    if (value <= BigDecimal.ZERO) {
        return null
    }
    return value.stripTrailingZeros().toPlainString()
}

private fun merchantFrom(text: String, afterAmount: Int): String? {
    val named = explicitMerchant.find(text)?.groups?.get("name")?.value
    if (named != null) {
        val clean = cleanMerchant(named)
        if (clean != null) {
            return clean
        }
    }
    if (afterAmount > text.length) {
        return null
    }
    return cleanMerchant(text.substring(afterAmount))
}

private fun cleanMerchant(raw: String): String? {
    val withoutCurrency = currencyPrefix.replace(raw.trim(), "")
    val line = withoutCurrency.lineSequence().first().trim { it.isWhitespace() || it in ".,;:" }
    if (line.length < 2 || !line.any { it.isLetter() }) {
        return null
    }
    return line.take(80)
}
