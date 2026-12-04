package com.personalos.personal_os.bank

/**
 * SPEC.md не перечисляет package id банков.
 * В белый список входят только три имени, которые задала задача.
 */
object BankPackages {
    val allowed: Set<String> = setOf(
        "ru.tinkoff.mb",
        "ru.sberbankmobile",
        "ru.alfabank.mobile.android",
    )
}
