package ru.pack.panel

import java.io.IOException
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

/** Selection and paging adapters over existing, permission-scoped v2 responses. */
object MobileWorkspace {
    fun accounts(
        bootstrap: JSONObject?,
        section: String,
        market: String,
        account: String = "",
    ): List<JSONObject> =
        bootstrap?.obj("accounts")?.rows(section).orEmpty().filter {
            (market.isEmpty() || it.text("marketplace") == market) &&
                (account.isEmpty() || it.text("id") == account)
        }

    fun queue(board: JSONObject, market: String, account: String = "") =
        board.rows("queue").filter {
            (market.isEmpty() || it.text("marketplace") == market) &&
                (account.isEmpty() || it.text("account_id") == account)
        }

    fun scanAccount(board: JSONObject, accounts: List<JSONObject>, raw: String): String? {
        if (accounts.size == 1) return accounts.single().text("id")
        val ids = accounts.map { it.text("id") }.toSet()
        val eligible =
            board.rows("queue").filter { order ->
                order.text("account_id") in ids &&
                    (!order.optBoolean("busy") || order.optBoolean("mine"))
            }
        val labels =
            eligible
                .filter { raw == it.text("posting_number") || raw == it.text("secondary_number") }
                .map { it.text("account_id") }
                .distinct()
        // A label shared by cabinets must not silently choose an unrelated shipment.
        if (labels.isNotEmpty()) return labels.singleOrNull()
        return eligible
            .firstOrNull { order -> order.rows("items").any { raw in it.strings("codes") } }
            ?.text("account_id")
    }

    fun mergeReturns(
        workspaces: List<JSONObject>,
        day: String,
        page: Int,
        previous: JSONObject? = null,
    ): JSONObject {
        val first = workspaces.firstOrNull() ?: previous ?: json("day" to day)
        fun listing(key: String): JSONObject {
            val lists = workspaces.map { it.obj(key) }
            val items = lists.flatMap { it.rows("items") }.distinctBy { it.text("id") }
            return json(
                "items" to JSONArray(items),
                "total" to lists.sumOf { it.optInt("total") },
                "page" to page,
                "pages" to (lists.maxOfOrNull { it.optInt("pages", 1) } ?: 1),
            )
        }
        val preview = JSONObject(first.obj("preview").toString())
        for (field in listOf("count", "accounts", "acts")) preview.put(
            field,
            workspaces.sumOf { it.obj("preview").optInt(field) },
        )
        // counters/account_counts already describe all authorized accounts, never multiply them.
        return json(
            "day" to day,
            "preview" to preview,
            "pickup" to listing("pickup"),
            "review" to listing("review"),
            "acts" to JSONArray(workspaces.flatMap { it.rows("acts") }.distinctBy { it.text("id") }),
        )
    }

    /** Captured account scope and UUID stay identical after a lost partial response. */
    fun accountBody(body: JSONObject, account: String): JSONObject =
        JSONObject(body.toString()).put("account_id", account).apply {
            if (has("command_id"))
                put(
                    "command_id",
                    UUID.nameUUIDFromBytes(
                            (body.text("command_id") + ":" + account).toByteArray(Charsets.UTF_8)
                        )
                        .toString(),
                )
        }

    fun scopedReply(kind: String, replies: List<JSONObject>): JSONObject {
        if (kind == "sync") {
            if (
                replies.any {
                    it.optJSONArray("run_ids") == null || it.optJSONArray("errors") == null
                }
            )
                throw IOException("Ответ обновления не подтверждён")
            return json(
                "run_ids" to JSONArray(replies.flatMap { it.strings("run_ids") }),
                "errors" to JSONArray(replies.flatMap { it.strings("errors") }),
            )
        }
        if (
            kind != "create-acts" ||
                replies.any { it.opt("ok") != true || it.optJSONArray("act_ids") == null }
        )
            throw IOException("Ответ операции не подтверждён")
        return json("ok" to true, "act_ids" to JSONArray(replies.flatMap { it.strings("act_ids") }))
    }
}
