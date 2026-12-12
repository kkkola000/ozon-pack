package ru.pack.panel

import java.io.IOException
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class MobileWorkspaceTest {
    private val accounts =
        listOf(
            json("id" to "a", "marketplace" to "ozon"),
            json("id" to "b", "marketplace" to "ozon"),
            json("id" to "c", "marketplace" to "yandex"),
        )

    private fun order(account: String, label: String, code: String, busy: Boolean = false) =
        json(
            "account_id" to account,
            "marketplace" to if (account == "c") "yandex" else "ozon",
            "posting_number" to label,
            "secondary_number" to "ii$label",
            "busy" to busy,
            "items" to JSONArray().put(json("codes" to JSONArray(listOf(code)))),
        )

    @Test
    fun marketplaceSelectionIncludesEveryPermittedCabinetOnly() {
        val bootstrap =
            json(
                "accounts" to
                    json("pack" to JSONArray(accounts), "returns" to JSONArray(listOf(accounts[2])))
            )
        assertEquals(
            listOf("a", "b"),
            MobileWorkspace.accounts(bootstrap, "pack", "ozon").map { it.text("id") },
        )
        assertTrue(MobileWorkspace.accounts(bootstrap, "returns", "ozon").isEmpty())
        val board =
            json(
                "queue" to JSONArray(listOf(order("a", "1", "product"), order("c", "2", "product")))
            )
        assertEquals(
            listOf("c"),
            MobileWorkspace.queue(board, "yandex").map { it.text("account_id") },
        )
    }

    @Test
    fun scannerRespectsMarketplaceAndOccupiedOrdersAndPromptsForAmbiguousLabels() {
        val board =
            json(
                "queue" to
                    JSONArray(
                        listOf(
                            order("c", "y", "product"),
                            order("a", "1", "product", true),
                            order("b", "2", "product"),
                        )
                    )
            )
        assertEquals("b", MobileWorkspace.scanAccount(board, accounts.take(2), "product"))
        assertNull(MobileWorkspace.scanAccount(board, accounts.take(2), "iiy"))
        assertEquals("b", MobileWorkspace.scanAccount(board, accounts.take(2), "ii2"))
        val ambiguous =
            json("queue" to JSONArray(listOf(order("a", "same", "x"), order("b", "same", "x"))))
        assertNull(MobileWorkspace.scanAccount(ambiguous, accounts.take(2), "same"))
    }

    @Test
    fun combinesCabinetPagesWithoutMultiplyingGlobalCounters() {
        fun workspace(id: String, count: Int, pages: Int) =
            json(
                "preview" to
                    json(
                        "count" to count,
                        "accounts" to 1,
                        "acts" to 1,
                        "counters" to json("pickup" to 170, "acceptance" to 3),
                        "account_counts" to json("pickup" to json("a" to 120, "b" to 50)),
                    ),
                "pickup" to
                    json(
                        "items" to JSONArray().put(json("id" to id)),
                        "total" to count,
                        "pages" to pages,
                    ),
                "acts" to JSONArray().put(json("id" to "act-$id")),
            )
        val merged =
            MobileWorkspace.mergeReturns(
                listOf(workspace("a", 120, 3), workspace("b", 50, 1)),
                "2026-12-09",
                2,
            )
        assertEquals(listOf("a", "b"), merged.obj("pickup").rows("items").map { it.text("id") })
        assertEquals(170, merged.obj("pickup").optInt("total"))
        assertEquals(3, merged.obj("pickup").optInt("pages"))
        assertEquals(2, merged.obj("pickup").optInt("page"))
        assertEquals(170, merged.obj("preview").obj("counters").optInt("pickup"))
        val empty = MobileWorkspace.mergeReturns(emptyList(), "2026-12-09", 1, merged)
        assertTrue(empty.rows("acts").isEmpty())
        assertEquals(0, empty.obj("preview").optInt("count"))
        assertEquals(170, empty.obj("preview").obj("counters").optInt("pickup"))
    }

    @Test
    fun partialRetryKeepsEachCabinetsOwnCommandAndOriginalBody() {
        val command = UUID.randomUUID().toString()
        val original = json("command_id" to command, "day" to "2026-12-09", "account_id" to null)
        val first = MobileWorkspace.accountBody(original, "a")
        assertEquals(first.toString(), MobileWorkspace.accountBody(original, "a").toString())
        assertNotEquals(
            first.text("command_id"),
            MobileWorkspace.accountBody(original, "b").text("command_id"),
        )
        assertEquals(command, original.text("command_id"))
        assertTrue(original.isNull("account_id"))
        assertEquals("a", first.text("account_id"))
    }

    @Test
    fun aggregationPreservesSyncFailuresAndRejectsUnacknowledgedActs() {
        val sync =
            MobileWorkspace.scopedReply(
                "sync",
                listOf(
                    json("run_ids" to JSONArray(listOf("run")), "errors" to JSONArray()),
                    json(
                        "run_ids" to JSONArray(),
                        "errors" to JSONArray(listOf("Ключи изменились")),
                    ),
                ),
            )
        assertEquals(listOf("run"), sync.strings("run_ids"))
        assertEquals(listOf("Ключи изменились"), sync.strings("errors"))
        try {
            MobileWorkspace.scopedReply(
                "create-acts",
                listOf(json("ok" to true, "act_ids" to JSONArray()), JSONObject()),
            )
            fail("Incomplete acknowledgement must retain the pending command")
        } catch (_: IOException) {}
    }
}
