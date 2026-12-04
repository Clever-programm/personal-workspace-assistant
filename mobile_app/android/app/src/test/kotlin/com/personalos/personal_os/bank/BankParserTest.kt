package com.personalos.personal_os.bank

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class BankParserTest {
    @Test
    fun purchaseWithThousandsAndShop() {
        val parsed = parseBankText("Покупка 1 234,56 ₽ в Пятёрочка")
        assertEquals("1234.56", parsed?.amount)
        assertEquals("Пятёрочка", parsed?.merchant)
    }

    @Test
    fun rubMerchantAfterCurrency() {
        val parsed = parseBankText("Списание 500.00 RUB. OZON")
        assertEquals("500", parsed?.amount)
        assertEquals("OZON", parsed?.merchant)
    }

    @Test
    fun amountWithoutMerchantIsDropped() {
        assertNull(parseBankText("Перевод 100 руб"))
    }
}
