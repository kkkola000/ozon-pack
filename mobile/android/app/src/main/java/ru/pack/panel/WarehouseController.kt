package ru.pack.panel

import android.content.Context
import android.os.Handler
import android.os.Looper
import java.io.File
import java.net.URLEncoder
import java.time.LocalDate
import java.time.ZoneId
import java.util.UUID
import java.util.concurrent.Executors
import org.json.JSONArray
import org.json.JSONObject

class WarehouseController(
    private val context: Context,
    val vault: Vault,
    private val changed: () -> Unit,
    private val openFile: (File) -> Unit,
) {
    private val handler = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor()
    private val printExecutor = Executors.newSingleThreadExecutor()
    val printer = NetworkPrinter(context, vault)
    var api: PanelApi? = null
        private set

    var bootstrap: JSONObject? = null
        private set

    var board = JSONObject()
        private set

    var returns = JSONObject()
        private set

    var session: JSONObject? = null
        private set

    var act: JSONObject? = null
        private set

    var returnId: String? = null
        private set

    var section = "pack"
        private set

    var returnTab = "acceptance"
        private set

    var market = ""
        private set

    var requestedAccountScan: String? = null
        private set

    var account = ""
        private set

    var day = LocalDate.now(ZoneId.of("Europe/Moscow")).toString()
        private set

    var returnsPage = 1
        private set

    var busy = false
        private set

    var message = ""
        private set

    var error = false
        private set

    var pending: JSONObject? = null
        private set

    var printerMessage = ""
        private set

    var printing = false
        private set

    private var foreground = false
    private var initialized = false
    private var lastHeartbeat = 0L
    private var lastBoard = 0L
    private var lastReturns = 0L
    private var activationKey = ""
    private var printKey = ""
    private val queue = ArrayDeque<String>()
    val user
        get() = bootstrap?.obj("user") ?: vault.get("auth")?.obj("user") ?: JSONObject()

    val scope
        get() = vault.scope(api?.base ?: "", user.text("id"))

    private fun key(name: String) = "$name:$scope"

    private fun display(text: String, failed: Boolean = false) {
        message = text
        error = failed
        changed()
    }

    init {
        vault.get("auth")?.let { saved ->
            try {
                api =
                    PanelApi(saved.text("server"), saved.text("session_token"), saved.text("csrf"))
            } catch (_: IllegalArgumentException) {
                // A legacy HTTP token must never be replayed or moved to another origin.
                vault.put("auth", null)
                message = "Для подключения введите HTTPS-адрес панели и войдите заново"
                error = true
            }
        }
    }

    fun resume() {
        foreground = true
        if (api != null && !initialized && !busy) connect() else pollLater(0)
    }

    fun pause() {
        foreground = false
        handler.removeCallbacks(poll)
    }

    fun close() {
        pause()
        executor.shutdown()
        printExecutor.shutdown()
    }

    private fun work(task: () -> JSONObject, done: (JSONObject) -> Unit) {
        if (busy) return
        busy = true
        changed()
        executor.execute {
            try {
                val result = task()
                handler.post {
                    busy = false
                    // Individual screens may choose a slower poll; do not overwrite it afterwards.
                    pollLater(500)
                    try {
                        done(result)
                    } catch (e: Exception) {
                        display(e.message ?: "Не удалось сохранить ответ", true)
                    }
                    changed()
                }
            } catch (e: Exception) {
                handler.post {
                    busy = false
                    if (e is ApiFailure && e.status == 401) {
                        bootstrap = null
                        initialized = false
                        api = null
                    }
                    val reason = when (e) {
                        is javax.net.ssl.SSLHandshakeException,
                        is javax.net.ssl.SSLPeerUnverifiedException ->
                            "Не удалось проверить HTTPS-соединение. Проверьте адрес и сертификат панели."
                        else -> e.message ?: "Нет связи с панелью"
                    }
                    display(reason, true)
                    pollLater(3000)
                }
            }
        }
    }

    fun login(server: String, login: String, password: String) {
        if (busy) return
        val client =
            try {
                PanelApi(server).also {
                    vault.put("login-preferences", json("server" to it.base, "login" to login))
                }
            } catch (e: Exception) {
                display(e.message ?: "Проверьте адрес", true)
                return
            }
        work({
            client.request("/api/v2/mobile/login", json("login" to login, "password" to password))
        }) { result ->
            client.token = result.text("session_token")
            client.csrf = result.text("csrf")
            try {
                vault.put(
                    "auth",
                    json(
                        "server" to client.base,
                        "session_token" to client.token,
                        "csrf" to client.csrf,
                        "user" to result.obj("user"),
                    ),
                )
                api = client
                connect()
            } catch (e: Exception) {
                display(e.message ?: "Не удалось сохранить сеанс", true)
            }
        }
    }

    fun connect() {
        val client = api ?: return
        work({ client.request("/api/v2/mobile/bootstrap") }) { result ->
            if (result.optInt("protocol") != 1) {
                display("Версия API не поддерживается. Обновите приложение", true)
                return@work
            }
            bootstrap = result
            initialized = true
            client.csrf = result.text("csrf")
            vault.put(
                "auth",
                json(
                    "server" to client.base,
                    "session_token" to client.token,
                    "csrf" to client.csrf,
                    "user" to result.obj("user"),
                ),
            )
            if (section !in result.obj("user").strings("sections")) {
                section = result.obj("user").strings("sections").firstOrNull() ?: "pack"
            }
            day = result.text("day", day)
            pending = vault.get(key("pending"))
            display(
                if (pending != null) "Проверьте сохранение предыдущего запроса" else "Подключено"
            )
            restoreSession()
        }
    }

    private fun restoreSession() {
        val client = api ?: return
        if (!user.strings("sections").contains("pack")) {
            refresh()
            return
        }
        work({
            val active = client.request("/api/v2/assembly/current")
            if (active.optJSONObject("session") == null) {
                vault
                    .get(key("last-assembly"))
                    ?.text("id")
                    ?.takeIf { it.isNotEmpty() }
                    ?.let {
                        active.put(
                            "session",
                            client.request("/api/v2/assembly/$it").optJSONObject("session"),
                        )
                    }
            }
            active
        }) { result ->
            session = result.optJSONObject("session")
            refresh()
            recoverPrintQueue()
        }
    }

    fun switchSection(value: String) {
        if (busy || pending != null) return
        if (value !in user.strings("sections")) return
        if (section == value) {
            changed()
            return
        }
        section = value
        market = ""
        account = ""
        returnsPage = 1
        act = null
        returnId = null
        display("")
        refresh()
    }

    fun selectedAccounts() = MobileWorkspace.accounts(bootstrap, section, market, account)

    fun setMarket(value: String) {
        if (busy || pending != null || value !in listOf("", "ozon", "yandex", "avito")) return
        if (section == "pack" && session != null || section == "returns" && act != null) return
        market = value
        account = ""
        returnsPage = 1
        returnId = null
        refresh()
    }

    fun cancelScanAccountChoice() {
        requestedAccountScan = null
    }

    fun chooseScanAccount(value: String) {
        val raw = requestedAccountScan ?: return
        if (selectedAccounts().none { it.text("id") == value }) return
        requestedAccountScan = null
        account = value
        scan(raw)
    }

    fun leaveReceipt() {
        if (!busy && pending == null) {
            returnId = null
            changed()
        }
    }

    fun setAccount(value: String) {
        if (busy || pending != null) return
        account = value
        returnsPage = 1
        act = null
        returnId = null
        refresh()
    }

    fun setDay(value: String) {
        if (busy || pending != null) return
        day = value
        returnsPage = 1
        refresh()
    }

    fun setReturnsPage(value: Int) {
        if (busy || pending != null || value < 1) return
        returnsPage = value
        refresh()
    }

    fun setReturnTab(value: String) {
        if (busy || pending != null || value !in listOf("pickup", "acceptance")) return
        returnTab = value
        act = null
        returnId = null
        refresh()
    }

    private fun query(vararg pairs: Pair<String, String>) =
        pairs
            .filter { it.second.isNotEmpty() }
            .joinToString("&") { it.first + "=" + URLEncoder.encode(it.second, "UTF-8") }

    fun refresh() {
        if (busy || api == null || bootstrap == null) return
        val client = api!!
        if (section == "pack")
            work({ client.request("/api/v2/assembly/board?" + query("account_id" to account)) }) {
                board = it
                lastBoard = System.currentTimeMillis()
            }
        else {
            val selectedDay = day
            val selectedPage = returnsPage
            val ids =
                if (account.isNotEmpty()) listOf(account)
                else if (market.isNotEmpty()) selectedAccounts().map { it.text("id") }
                else listOf("")
            work({
                MobileWorkspace.mergeReturns(
                    ids.map { aid ->
                        client.request(
                            "/api/v2/mobile/returns?" +
                                query(
                                    "account_id" to aid,
                                    "day" to selectedDay,
                                    "page" to selectedPage.toString(),
                                )
                        )
                    },
                    selectedDay,
                    selectedPage,
                    returns,
                )
            }) {
                returns = it
                lastReturns = System.currentTimeMillis()
            }
        }
    }

    private fun scopedMutation(
        path: String,
        body: JSONObject,
        kind: String,
        command: Boolean = false,
    ) {
        val targets =
            if (account.isNotEmpty() || market.isEmpty()) null
            else selectedAccounts().map { it.text("id") }
        if (targets != null && targets.isEmpty()) {
            display("На выбранной площадке нет доступных кабинетов", true)
            return
        }
        mutate(path, body, kind, command, targets)
    }

    fun syncOrders() =
        scopedMutation(
            "/api/v2/assembly/refresh",
            json("account_id" to account.ifEmpty { null }),
            "sync",
        )

    fun syncReturns() =
        scopedMutation(
            "/api/v2/returns/sync",
            json(
                "account_id" to account.ifEmpty { null },
                "stream" to if (returnTab == "pickup") "pickup" else "received",
                "day" to day.takeIf { returnTab == "acceptance" },
            ),
            "sync",
        )

    fun createActs() =
        scopedMutation(
            "/api/v2/returns/daily-acts",
            json("day" to day, "account_id" to account.ifEmpty { null }),
            "create-acts",
            true,
        )

    fun openShipment(id: String, accountId: String = account) {
        mutate(
            "/api/v2/assembly/open",
            json("shipment_id" to id, "account_id" to accountId.ifEmpty { null }),
            "open",
        )
    }

    fun scan(raw: String) {
        if (requestedAccountScan != null) {
            display("Сначала выберите кабинет для скана", true)
            return
        }
        if (raw.isEmpty() || raw.length > 4096) return
        if (api == null || bootstrap == null) {
            display("Войдите в панель", true)
            return
        }
        if (pending != null) {
            display("Сначала повторите незавершённый запрос", true)
            return
        }
        if (busy) {
            if (queue.size < 20) {
                queue.addLast(raw)
                display("Скан ожидает обработки")
            } else display("Дождитесь обработки предыдущих сканов", true)
            return
        }
        if (section == "returns") {
            if (market.isNotEmpty() && selectedAccounts().isEmpty()) {
                display("На выбранной площадке нет доступных кабинетов", true)
                return
            }
            if (act != null && returnId != null && !receiptDone())
                changeAct("scan", json("code" to raw, "return_id" to returnId))
            else
                mutate(
                    "/api/v2/returns/scan",
                    json(
                        "code" to raw,
                        "account_id" to
                            account
                                .ifEmpty {
                                    if (market.isNotEmpty() && selectedAccounts().size == 1)
                                        selectedAccounts().single().text("id")
                                    else ""
                                }
                                .ifEmpty { null },
                    ),
                    "lookup-return",
                    false,
                )
            return
        }
        val s = session
        when (s?.text("status")) {
            null -> {
                val aid =
                    if (account.isNotEmpty()) account
                    else if (market.isEmpty()) ""
                    else MobileWorkspace.scanAccount(board, selectedAccounts(), raw)
                if (aid == null) {
                    if (selectedAccounts().isEmpty())
                        display("На выбранной площадке нет доступных кабинетов", true)
                    else {
                        requestedAccountScan = raw
                        display("Выберите кабинет для этого скана")
                    }
                    return
                }
                mutate(
                    "/api/v2/assembly/open",
                    json("code" to raw, "account_id" to aid.ifEmpty { null }),
                    "open",
                )
            }
            "scanning" -> assemblyAction("scan", json("code" to raw))
            "blocked" -> assemblyAction("retry")
            "opening" -> {
                if (queue.size < 20) queue.addLast(raw)
                display("Проверяем состав отправления…")
            }
            "ready",
            "cancelled",
            "expired",
            "stale" -> display("Вернитесь к очереди для следующей сборки", true)
            else -> display("Дождитесь ответа площадки")
        }
    }

    fun assemblyAction(action: String, extra: JSONObject = JSONObject()) {
        val s = session ?: return
        extra.put("lease_token", s.text("lease_token")).put("revision", s.optInt("revision"))
        mutate("/api/v2/assembly/${s.text("id")}/$action", extra, action)
    }

    fun saveLayout(groups: List<List<String>>) {
        assemblyAction("layout", json("groups" to JSONArray(groups.map { JSONArray(it) })))
    }

    fun leaveAssembly() {
        if (busy || pending != null) return
        session = null
        activationKey = ""
        queue.clear()
        vault.put(key("last-assembly"), null)
        refresh()
    }

    fun openAct(id: String, record: String? = null) {
        val client = api ?: return
        if (busy || pending != null) return
        work({ client.request("/api/v2/returns/acts/$id") }) {
            act = it
            returnId = record
            returnTab = "acceptance"
            display(
                if (record != null) "Сканируйте ШК товара"
                else "Сначала стикер отправления или возврата"
            )
            drain()
        }
    }

    fun leaveAct() {
        if (busy || pending != null) return
        act = null
        returnId = null
        refresh()
    }

    fun receiptDone(): Boolean {
        val lines = act?.rows("lines")?.filter { it.text("return_id") == returnId } ?: return false
        return lines.isNotEmpty() && lines.all { it.text("decision").isNotEmpty() }
    }

    fun changeAct(action: String, extra: JSONObject = JSONObject()) {
        val a = act ?: return
        extra.put("action", action).put("revision", a.optInt("revision"))
        mutate("/api/v2/returns/acts/${a.text("id")}", extra, "act-$action")
    }

    fun confirmReceive(record: JSONObject) {
        mutate(
            "/api/v2/returns/${record.text("id")}/receive",
            json("observed_at" to record.text("observed_at")),
            "receive",
            false,
        )
    }

    private fun mutate(
        path: String,
        body: JSONObject,
        kind: String,
        command: Boolean = true,
        accounts: List<String>? = null,
    ) {
        if (busy || pending != null) {
            display("Дождитесь результата предыдущего запроса", true)
            return
        }
        if (command) body.put("command_id", UUID.randomUUID().toString())
        val request = json("path" to path, "body" to body, "kind" to kind)
        if (accounts != null) request.put("accounts", JSONArray(accounts))
        try {
            vault.put(key("pending"), request)
            pending = request
            transmit(request)
        } catch (e: Exception) {
            display(e.message ?: "Не удалось сохранить запрос", true)
        }
    }

    fun retry() {
        if (!busy) pending?.let { transmit(it) }
    }

    private fun executeRequest(client: PanelApi, request: JSONObject): JSONObject {
        if (!request.has("accounts"))
            return client.request(request.text("path"), request.obj("body"))
        val results =
            request.strings("accounts").map { aid ->
                val body = MobileWorkspace.accountBody(request.obj("body"), aid)
                client.request(request.text("path"), body)
            }
        return MobileWorkspace.scopedReply(request.text("kind"), results)
    }

    private fun transmit(request: JSONObject) {
        val client = api ?: return
        busy = true
        changed()
        executor.execute {
            try {
                val result = executeRequest(client, request)
                val kind = request.text("kind")
                if (
                    kind == "print" && result.text("id").isEmpty() ||
                        request.text("path").startsWith("/api/v2/assembly/") &&
                            kind != "sync" &&
                            result.opt("ok") !is Boolean ||
                        kind.startsWith("act-") && result.optJSONObject("act") == null ||
                        kind == "create-acts" &&
                            (result.opt("ok") != true || result.optJSONArray("act_ids") == null) ||
                        kind == "sync" &&
                            (result.optJSONArray("run_ids") == null ||
                                result.optJSONArray("errors") == null) ||
                        kind == "lookup-return" && result.text("id").isEmpty()
                )
                    throw java.io.IOException("Ответ операции не подтверждён")
                handler.post {
                    try {
                        resolve(request, result)
                    } catch (e: Exception) {
                        busy = false
                        display(e.message ?: "Не удалось сохранить ответ", true)
                    }
                }
            } catch (e: Exception) {
                handler.post {
                    busy = false
                    if (e is ApiFailure && e.status in 400..499) {
                        if (e.status == 401) {
                            bootstrap = null
                            initialized = false
                            api = null
                            display(
                                "Сеанс завершён. Войдите тем же сотрудником для проверки запроса",
                                true,
                            )
                        } else {
                            try {
                                resolve(request, e.body, true)
                            } catch (saved: Exception) {
                                display(saved.message ?: "Не удалось сохранить ответ", true)
                            }
                            if (
                                request.text("kind") == "lookup-return" &&
                                    e.status == 409 &&
                                    market.isNotEmpty() &&
                                    selectedAccounts().size > 1
                            ) {
                                requestedAccountScan = request.obj("body").text("code")
                            }
                        }
                    } else {
                        queue.clear()
                        display(
                            "Связь прервана. Повторите запрос — прежний скан не будет засчитан дважды",
                            true,
                        )
                    }
                    changed()
                    pollLater(2000)
                }
            }
        }
    }

    private fun resolve(request: JSONObject, result: JSONObject, failed: Boolean = false) {
        busy = false
        // Keep the original command until its durable consequences have been stored.
        result.optJSONObject("session")?.let { applySession(it) }
        if (!failed && request.text("kind") == "print") persistPrint(result)
        vault.put(key("pending"), null)
        pending = null
        if (failed || result.opt("ok") == false) {
            queue.clear()
            display(result.text("message", result.text("detail", "Проверьте данные заказа")), true)
        } else {
            when (request.text("kind")) {
                "cancel" -> {
                    session = null
                    queue.clear()
                    vault.put(key("last-assembly"), null)
                    refresh()
                }
                "lookup-return" -> {
                    if (market.isNotEmpty() && result.text("marketplace") != market) {
                        display(
                            "Этот возврат относится к другой площадке. Выберите её вверху",
                            true,
                        )
                        return
                    }
                    val id = result.text("act_id")
                    if (id.isNotEmpty()) openAct(id, result.text("id"))
                    else
                        display(
                            "Для возврата ${result.text("posting_number")} составьте акт за дату получения",
                            true,
                        )
                }
                "create-acts" -> {
                    display("Акты составлены")
                    refresh()
                }
                "print" -> {
                    startPrints()
                }
                "sync" -> {
                    val errors = result.strings("errors")
                    display(
                        if (errors.isEmpty()) "Обновление запрошено. Данные загружаются в фоне"
                        else "Не все кабинеты обновлены: " + errors.joinToString("; "),
                        errors.isNotEmpty(),
                    )
                    lastBoard = 0
                    lastReturns = 0
                }
                else -> {
                    result.optJSONObject("act")?.let { act = it }
                    display(
                        if (receiptDone()) "Возврат обработан. Сканируйте следующий стикер"
                        else result.text("message", "Данные сохранены")
                    )
                }
            }
        }
        changed()
        maybePrint()
        pollLater(0)
        drain()
    }

    private fun applySession(next: JSONObject) {
        session = next
        vault.put(key("last-assembly"), json("id" to next.text("id")))
        if (next.text("status") == "ready") message = "Сборка завершена"
    }

    private fun drain() {
        if (
            !busy &&
                pending == null &&
                queue.isNotEmpty() &&
                (section != "pack" || session?.text("status") != "opening")
        )
            scan(queue.removeFirst())
    }

    private fun pollLater(delay: Long) {
        handler.removeCallbacks(poll)
        if (foreground) handler.postDelayed(poll, delay)
    }

    private val poll =
        object : Runnable {
            override fun run() {
                if (!foreground || api == null || bootstrap == null) return
                if (busy) {
                    pollLater(750)
                    return
                }
                if (pending != null) {
                    pollLater(2000)
                    return
                }
                val client = api!!
                val s = session
                val now = System.currentTimeMillis()
                if (s != null && section == "pack") {
                    work({
                        if (
                            now - lastHeartbeat > 20000 &&
                                s.text("status") in
                                    listOf("opening", "scanning", "blocked", "preparing")
                        ) {
                            client.request(
                                "/api/v2/assembly/${s.text("id")}/heartbeat",
                                json("lease_token" to s.text("lease_token")),
                            )
                            lastHeartbeat = now
                        }
                        client.request("/api/v2/assembly/${s.text("id")}")
                    }) { result ->
                        val next = result.optJSONObject("session") ?: return@work
                        applySession(next)
                        maybePrint()
                        val marker =
                            "${next.text("id")}:${next.optInt("revision")}:${next.obj("data").text("status")}:${next.text("refresh_status") }"
                        if (
                            next.text("status") == "opening" &&
                                next.text("refresh_status") in
                                    listOf("succeeded", "failed", "stale") &&
                                marker != activationKey
                        ) {
                            activationKey = marker
                            assemblyAction("activate")
                        } else {
                            drain()
                            pollLater(
                                if (
                                    next.text("status") in listOf("opening", "preparing") ||
                                        next.obj("data").text("status") in
                                            listOf("pending", "prepared", "checking")
                                )
                                    750
                                else 4000
                            )
                        }
                    }
                } else if (act != null && section == "returns") {
                    work({ client.request("/api/v2/returns/acts/${act!!.text("id")}") }) {
                        act = it
                        drain()
                        if (!busy) pollLater(4000)
                    }
                } else if (
                    section == "pack" && now - lastBoard > 8000 ||
                        section == "returns" && now - lastReturns > 8000
                )
                    refresh()
                else {
                    drain()
                    pollLater(1500)
                }
            }
        }

    fun logout() {
        if (busy || pending != null || printing) return
        if (
            session != null &&
                session!!.text("status") !in listOf("ready", "cancelled", "expired", "stale")
        ) {
            display("Завершите или отмените текущую сборку перед выходом", true)
            return
        }
        val client = api ?: return
        work({ client.request("/api/v2/mobile/logout", JSONObject()) }) {
            vault.put("auth", null)
            bootstrap = null
            api = null
            session = null
            act = null
            initialized = false
            changed()
        }
    }

    fun pdf(path: String) {
        val client = api ?: return
        work({
            val data = client.pdf(path)
            val folder = File(context.cacheDir, "documents").apply { mkdirs() }
            val file = File(folder, "pack-${UUID.randomUUID()}.pdf")
            file.writeBytes(data)
            json("file" to file.absolutePath)
        }) {
            openFile(File(it.text("file")))
        }
    }

    fun printLabel(label: JSONObject) {
        mutate(
            "/api/v2/printing/label",
            json(
                "request_id" to UUID.randomUUID().toString(),
                "label_id" to label.text("id"),
                "generation" to label.optInt("generation"),
                "session_id" to session?.text("id"),
            ),
            "print",
            false,
        )
    }

    private fun persistPrint(job: JSONObject) {
        vault.update(key("print-queue")) { old ->
            val list = old?.rows("jobs") ?: emptyList()
            if (list.any { it.text("id") == job.text("id") }) old
            else json("jobs" to JSONArray(list + job))
        }
    }

    private fun recoverPrintQueue() {
        if (printer.configured()) startPrints()
    }

    private fun maybePrint() {
        val s = session ?: return
        if (
            !printer.automatic() ||
                printing ||
                pending != null ||
                s.text("status") !in listOf("scanning", "preparing", "ready")
        )
            return
        val marker =
            "${s.text("id")}:${s.optInt("revision")}:${s.obj("data").text("status")}:${s.rows("labels").map{it.text("key")+it.text("status")}}"
        if (marker == printKey) return
        printKey = marker
        val client = PanelApi(api!!.base, api!!.token, api!!.csrf)
        val currentScope = scope
        printing = true
        changed()
        printExecutor.execute {
            try {
                val jobs =
                    client
                        .request("/api/v2/printing/assembly/${s.text("id")}", JSONObject())
                        .rows("jobs")
                for (job in jobs) if (job.text("state") == "prepared") {
                    vault.update("print-queue:$currentScope") { old ->
                        val saved = old?.rows("jobs") ?: emptyList()
                        if (saved.any { it.text("id") == job.text("id") }) old
                        else json("jobs" to JSONArray(saved + job))
                    }
                }
            } catch (e: Exception) {
                handler.post { printerMessage = e.message ?: "Печать недоступна" }
            }
            handler.post {
                printing = false
                startPrints()
                changed()
            }
        }
    }

    private fun startPrints() {
        if (printing || api == null || !printer.configured()) return
        val currentScope = scope
        val storeKey = "print-queue:$currentScope"
        val jobs = vault.get(storeKey)?.rows("jobs") ?: return
        if (jobs.isEmpty()) return
        printing = true
        val client = PanelApi(api!!.base, api!!.token, api!!.csrf)
        changed()
        printExecutor.execute {
            for (job in jobs) {
                val result =
                    try {
                        printer.deliver(client, currentScope, job)
                    } catch (e: Exception) {
                        e.message ?: "Печать не подтверждена"
                    }
                vault.update(storeKey) { old ->
                    json(
                        "jobs" to
                            JSONArray(
                                old?.rows("jobs")?.filter { it.text("id") != job.text("id") }
                                    ?: emptyList<JSONObject>()
                            )
                    )
                }
                handler.post {
                    printerMessage = result
                    changed()
                }
            }
            handler.post {
                printing = false
                changed()
            }
        }
    }

    fun testPrinter() {
        if (printing) return
        printing = true
        changed()
        printExecutor.execute {
            val result =
                try {
                    printer.test()
                    "Тест отправлен на XP-420B"
                } catch (e: Exception) {
                    e.message ?: "Принтер недоступен"
                }
            handler.post {
                printing = false
                printerMessage = result
                changed()
            }
        }
    }
}
