package ru.pack.panel

import android.content.Intent
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import java.util.UUID
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class WorkspaceInstrumentedTest {
    private val context
        get() = InstrumentationRegistry.getInstrumentation().targetContext

    private fun views(view: View): List<View> =
        listOf(view) +
            if (view is ViewGroup) (0 until view.childCount).flatMap { views(view.getChildAt(it)) }
            else emptyList()

    private fun waitFor(
        scenario: ActivityScenario<MainActivity>,
        predicate: (List<View>) -> Boolean,
    ) {
        val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(45)
        while (System.nanoTime() < until) {
            var found = false
            scenario.onActivity { found = predicate(views(it.window.decorView)) }
            if (found) return
            Thread.sleep(120)
        }
        fail("Workspace did not reach the expected native state")
    }

    private fun click(scenario: ActivityScenario<MainActivity>, predicate: (View) -> Boolean) {
        waitFor(scenario) { it.any { v -> predicate(v) && v.isEnabled } }
        scenario.onActivity { activity ->
            assertTrue(
                views(activity.window.decorView)
                    .first { predicate(it) && it.isEnabled }
                    .performClick()
            )
        }
    }

    private fun broadcast(code: String) {
        context.sendBroadcast(
            Intent("android.intent.ACTION_DECODE_DATA")
                .setPackage(context.packageName)
                .putExtra("barcode", code.toByteArray())
                .putExtra("length", code.toByteArray().size)
        )
    }

    private fun screenshot(scenario: ActivityScenario<MainActivity>, name: String) {
        scenario.onActivity { activity ->
            val root = activity.window.decorView
            val bitmap =
                android.graphics.Bitmap.createBitmap(
                    root.width,
                    root.height,
                    android.graphics.Bitmap.Config.ARGB_8888,
                )
            root.draw(android.graphics.Canvas(bitmap))
            java.io.File(context.cacheDir, "$name.png").outputStream().use {
                bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it)
            }
            bitmap.recycle()
        }
    }

    private class Fixture {
        val uid = UUID.randomUUID().toString()
        val accounts =
            listOf(
                json("id" to "a", "title" to "anex111", "marketplace" to "ozon"),
                json("id" to "b", "title" to "mkk1", "marketplace" to "ozon"),
                json("id" to "c", "title" to "yonder", "marketplace" to "yandex"),
            )
        val requests = CopyOnWriteArrayList<Pair<String, JSONObject>>()
        var loseSecondActReply = false
        var accepted = false
        @Volatile var pauseNextActRead = false
        val actReadStarted = java.util.concurrent.CountDownLatch(1)
        val releaseActRead = java.util.concurrent.CountDownLatch(1)

        fun item(a: String) =
            json(
                "name" to "Товар $a",
                "article" to "PF-$a",
                "quantity" to 1,
                "codes" to JSONArray(listOf("product-$a")),
            )

        fun act() =
            json(
                "id" to "act-a",
                "sequence" to 12,
                "day" to "2026-12-09",
                "account_title" to "anex111",
                "revision" to if (accepted) 2 else 1,
                "marked" to if (accepted) 1 else 0,
                "total" to 1,
                "can_confirm" to accepted,
                "lines" to
                    JSONArray()
                        .put(
                            json(
                                "id" to "line-a",
                                "return_id" to "return-a",
                                "posting_number" to "RETURN-A",
                                "name" to "Товар a",
                                "article" to "PF-a",
                                "quantity" to 1,
                                "scanned" to if (accepted) 1 else 0,
                                "decision" to if (accepted) "accepted" else "",
                            )
                        ),
            )

        fun reply(path: String, raw: ByteArray): Reply? {
            val body = if (raw.isEmpty()) JSONObject() else JSONObject(raw.toString(Charsets.UTF_8))
            requests.add(path to body)
            val value =
                when {
                    path.endsWith("/bootstrap") ->
                        json(
                            "protocol" to 1,
                            "csrf" to "test-csrf",
                            "day" to "2026-12-09",
                            "user" to
                                json(
                                    "id" to uid,
                                    "login" to "tester",
                                    "sections" to JSONArray(listOf("pack", "returns")),
                                ),
                            "accounts" to
                                json(
                                    "pack" to JSONArray(accounts),
                                    "returns" to JSONArray(accounts),
                                ),
                        )
                    path.endsWith("/current") -> json("session" to null)
                    path.contains("/assembly/board") ->
                        json(
                            "count" to 3,
                            "assembled" to 5,
                            "accounts" to
                                JSONArray(
                                    accounts.map { JSONObject(it.toString()).put("count", 1) }
                                ),
                            "queue" to
                                JSONArray(
                                    accounts.map { a ->
                                        json(
                                            "id" to "shipment-${a.text("id")}",
                                            "account_id" to a.text("id"),
                                            "account_title" to a.text("title"),
                                            "marketplace" to a.text("marketplace"),
                                            "posting_number" to "ORDER-${a.text("id")}",
                                            "secondary_number" to "ii-${a.text("id")}",
                                            "warehouse" to "Реутов",
                                            "state" to "awaiting_dispatch",
                                            "items" to JSONArray().put(item(a.text("id"))),
                                        )
                                    }
                                ),
                        )
                    path.startsWith("/api/v2/mobile/returns?") -> {
                        val aid =
                            android.net.Uri.parse("https://test$path")
                                .getQueryParameter("account_id")
                                .orEmpty()
                        val selected = accounts.filter { aid.isEmpty() || it.text("id") == aid }
                        json(
                            "preview" to
                                json(
                                    "count" to selected.size,
                                    "acts" to selected.size,
                                    "accounts" to selected.size,
                                    "counters" to json("pickup" to 3, "acceptance" to 3),
                                    "account_counts" to
                                        json(
                                            "pickup" to json("a" to 1, "b" to 1, "c" to 1),
                                            "acceptance" to json("a" to 1, "b" to 1, "c" to 1),
                                        ),
                                ),
                            "pickup" to
                                json(
                                    "items" to
                                        JSONArray(
                                            selected.map { a ->
                                                json(
                                                    "id" to "return-${a.text("id")}",
                                                    "posting_number" to
                                                        "RETURN-${a.text("id").uppercase()}",
                                                    "marketplace" to a.text("marketplace"),
                                                    "account_title" to a.text("title"),
                                                    "status_label" to "В пункте выдачи",
                                                    "items" to JSONArray().put(item(a.text("id"))),
                                                )
                                            }
                                        ),
                                    "total" to selected.size,
                                    "page" to 1,
                                    "pages" to 1,
                                ),
                            "review" to json("items" to JSONArray()),
                            "acts" to
                                JSONArray(
                                    selected.map { a ->
                                        json(
                                            "id" to "act-${a.text("id")}",
                                            "sequence" to 12,
                                            "account_title" to a.text("title"),
                                            "total" to 1,
                                            "marked" to 0,
                                            "day" to "2026-12-09",
                                        )
                                    }
                                ),
                        )
                    }
                    path.endsWith("/daily-acts") -> {
                        if (body.text("account_id") == "b" && loseSecondActReply) {
                            loseSecondActReply = false
                            return null
                        }
                        json(
                            "ok" to true,
                            "act_ids" to JSONArray(listOf("act-${body.text("account_id")}")),
                        )
                    }
                    path == "/api/v2/returns/scan" ->
                        json(
                            "id" to "return-a",
                            "act_id" to "act-a",
                            "marketplace" to "ozon",
                            "posting_number" to "RETURN-A",
                        )
                    path == "/api/v2/returns/acts/act-a" && raw.isNotEmpty() -> {
                        assertEquals("scan", body.text("action"))
                        assertEquals("return-a", body.text("return_id"))
                        assertEquals("product-a", body.text("code"))
                        accepted = true
                        json("ok" to true, "act" to act())
                    }
                    path.startsWith("/api/v2/returns/acts/") -> {
                        if (pauseNextActRead) {
                            pauseNextActRead = false
                            actReadStarted.countDown()
                            check(releaseActRead.await(20, TimeUnit.SECONDS))
                        }
                        act()
                    }
                    else -> json("ok" to true)
                }
            return Reply(value.toString().toByteArray())
        }
    }

    private fun withWorkspace(block: (ActivityScenario<MainActivity>, Fixture) -> Unit) {
        val vault = Vault(context)
        val oldAuth = vault.get("auth")
        val oldPrinter = vault.get("printer")
        val fixture = Fixture()
        TinyHttps(fixture::reply).use { server ->
            try {
                vault.put("printer", null)
                vault.put(
                    "auth",
                    json(
                        "server" to "https://127.0.0.1:${server.port}",
                        "session_token" to "test-workspace",
                        "csrf" to "test-csrf",
                        "user" to json("id" to fixture.uid),
                    ),
                )
                ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                    waitFor(scenario) { all ->
                        all.any { it.tag == "market-strip" } &&
                            all.any { it.tag == "nav-settings" && it.isEnabled }
                    }
                    block(scenario, fixture)
                }
            } finally {
                vault.put("auth", oldAuth)
                vault.put("printer", oldPrinter)
            }
        }
    }

    @Test
    fun marketplaceNavigationAndCameraMatchTheNativeLayoutAndKeepPrinterEdits() =
        withWorkspace { scenario, _ ->
            scenario.onActivity { activity ->
                val all = views(activity.window.decorView)
                assertEquals(3, all.count { it.tag?.toString()?.startsWith("nav-") == true })
                val scanner = all.filterIsInstance<ScanField>().single()
                assertSame(scanner.parent, all.first { it.tag == "scan-camera" }.parent)
                assertFalse(scanner.showSoftInputOnFocus)
            }
            screenshot(scenario, "assembly-queue")
            click(scenario) { it.tag == "market-yandex" }
            waitFor(scenario) { all ->
                all.filterIsInstance<TextView>().any { it.text == "ORDER-c" } &&
                    all.filterIsInstance<TextView>().none { it.text == "ORDER-a" } &&
                    all.any { it.tag == "nav-settings" && it.isEnabled }
            }
            click(scenario) { it.tag == "nav-settings" }
            scenario.onActivity { activity ->
                val all = views(activity.window.decorView)
                assertTrue(all.none { it is ScanField })
                all.filterIsInstance<EditText>()
                    .first { it.hint == "IP-адрес принтера" }
                    .setText("192.168.1.55")
            }
            screenshot(scenario, "settings")
            // Controller callbacks must not reconstruct the settings form and erase an unsaved IP.
            Thread.sleep(2200)
            scenario.onActivity { activity ->
                assertEquals(
                    "192.168.1.55",
                    views(activity.window.decorView)
                        .filterIsInstance<EditText>()
                        .first { it.hint == "IP-адрес принтера" }
                        .text
                        .toString(),
                )
            }
            click(scenario) { it is Button && it.text == "Сохранить" }
            assertEquals("192.168.1.55", Vault(context).get("printer")?.text("host"))
            click(scenario) { it.tag == "nav-pack" }
            waitFor(scenario) { all ->
                all.any { it.tag == "market-yandex" && it.isSelected } &&
                    all.any { it is ScanField && it.isFocused }
            }
            click(scenario) { it.tag == "nav-returns" }
            click(scenario) { it.tag == "returns-pickup" }
            waitFor(scenario) { all ->
                all.none { it is ScanField } && all.any { it.tag == "market-strip" }
            }
            screenshot(scenario, "returns-pickup")
            click(scenario) { it.tag == "market-ozon" }
            waitFor(scenario) { all ->
                all.filterIsInstance<TextView>().any { it.text == "RETURN-B" } &&
                    all.filterIsInstance<TextView>().none { it.text == "RETURN-C" }
            }
            click(scenario) { it.tag == "returns-acceptance" }
            waitFor(scenario) { all ->
                all.any { it is ScanField && it.isFocused } &&
                    all.filterIsInstance<Button>().any { it.text == "Сформировать акт" }
            }
            screenshot(scenario, "returns-acceptance")
        }

    @Test
    fun marketplaceActRetryIsScopedAndReturnAcceptanceStillRequiresLabelThenProduct() =
        withWorkspace { scenario, fixture ->
            click(scenario) { it.tag == "nav-returns" }
            click(scenario) { it.tag == "market-ozon" }
            fixture.loseSecondActReply = true
            click(scenario) { it is Button && it.text == "Сформировать акт" }
            click(scenario) { it is Button && it.text == "Повторить прежний запрос" }
            waitFor(scenario) { all ->
                fixture.requests.count { it.first.endsWith("/daily-acts") } == 4 &&
                    all.none { it is Button && it.text == "Повторить прежний запрос" } &&
                    all.any { it.contentDescription == "Открыть акт №12" && it.isEnabled }
            }
            val commands =
                fixture.requests.filter { it.first.endsWith("/daily-acts") }.map { it.second }
            assertEquals(listOf("a", "b", "a", "b"), commands.map { it.text("account_id") })
            assertEquals(commands[0].toString(), commands[2].toString())
            assertEquals(commands[1].toString(), commands[3].toString())
            click(scenario) { it.contentDescription == "Открыть акт №12" }
            waitFor(scenario) { all ->
                all.filterIsInstance<Button>().any { it.text == "Товары возврата" } &&
                    all.any { it is ScanField && it.isFocused }
            }
            assertTrue(fixture.requests.none { it.first == "/api/v2/returns/scan" })
            fixture.pauseNextActRead = true
            assertTrue(fixture.actReadStarted.await(15, TimeUnit.SECONDS))
            broadcast("ii-return-a")
            waitFor(scenario) { all ->
                all.filterIsInstance<TextView>().any { it.text == "Скан ожидает обработки" }
            }
            fixture.releaseActRead.countDown()
            waitFor(scenario) { all ->
                all.filterIsInstance<TextView>().any { it.text == "Сканируйте ШК товара" } &&
                    all.any { it is ScanField && it.isFocused }
            }
            broadcast("product-a")
            waitFor(scenario) { all ->
                all.filterIsInstance<TextView>().any { it.text == "Принят" }
            }
            assertTrue(fixture.accepted)
            assertEquals(
                listOf("ii-return-a"),
                fixture.requests
                    .filter { it.first == "/api/v2/returns/scan" }
                    .map { it.second.text("code") },
            )
        }
}
