package ru.pack.panel

import android.app.AlertDialog
import android.app.DatePickerDialog
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.inputmethod.InputMethodManager
import android.widget.*
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.FileProvider
import java.io.File
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.math.roundToInt
import org.json.JSONObject

/** Native screens; the scanner field deliberately has no soft-keyboard connection. */
class MainActivity : ComponentActivity() {
    private lateinit var controller: WarehouseController
    private lateinit var vault: Vault
    private lateinit var hardware: UrovoScanner
    private lateinit var frame: LinearLayout
    private var scanner: ScanField? = null
    private var scroll: ScrollView? = null
    private var modal = false
    private var foreground = false
    private var scanTarget: EditText? = null
    private var lastCode = ""
    private var lastSource = ""
    private var lastAt = 0L
    private val bg = Color.rgb(248, 249, 250)
    private val muted = Color.rgb(99, 109, 123)
    private val green = Color.rgb(25, 120, 79)
    private val red = Color.rgb(194, 48, 48)
    private val camera =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            if (result.resultCode == RESULT_OK)
                result.data?.getStringExtra("code")?.let { receive(it, "camera") }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        vault = Vault(this)
        frame =
            LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setBackgroundColor(bg)
            }
        frame.setOnApplyWindowInsetsListener { view, insets ->
            @Suppress("DEPRECATION")
            if (android.os.Build.VERSION.SDK_INT >= 30) {
                val pad = insets.getInsets(android.view.WindowInsets.Type.systemBars())
                view.setPadding(pad.left, pad.top, pad.right, pad.bottom)
            } else
                view.setPadding(
                    insets.systemWindowInsetLeft,
                    insets.systemWindowInsetTop,
                    insets.systemWindowInsetRight,
                    insets.systemWindowInsetBottom,
                )
            insets
        }
        setContentView(frame)
        controller = WarehouseController(this, vault, { render() }, { openPdf(it) })
        hardware = UrovoScanner(this) { code, source -> receive(code, source) }
        onBackPressedDispatcher.addCallback(
            this,
            object : androidx.activity.OnBackPressedCallback(true) {
                override fun handleOnBackPressed() {
                    back()
                }
            },
        )
        @Suppress("DEPRECATION")
        window.setSoftInputMode(
            android.view.WindowManager.LayoutParams.SOFT_INPUT_STATE_HIDDEN or
                android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE
        )
        render()
    }

    override fun onResume() {
        super.onResume()
        foreground = true
        controller.resume()
        if (controller.bootstrap != null) hardware.start()
    }

    override fun onPause() {
        foreground = false
        hardware.stop()
        controller.pause()
        super.onPause()
    }

    override fun onDestroy() {
        controller.close()
        super.onDestroy()
    }

    private fun dp(value: Int) = (value * resources.displayMetrics.density).roundToInt()

    private fun text(
        value: String,
        size: Float = 14f,
        bold: Boolean = false,
        color: Int = Color.BLACK,
    ) =
        TextView(this).apply {
            text = value
            textSize = size
            setTextColor(color)
            if (bold) setTypeface(typeface, Typeface.BOLD)
            setPadding(0, dp(4), 0, dp(4))
        }

    private fun column() = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }

    private fun row() =
        LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }

    private fun shape(color: Int = Color.WHITE) =
        GradientDrawable().apply {
            setColor(color)
            cornerRadius = dp(14).toFloat()
            setStroke(dp(1), Color.rgb(224, 228, 233))
        }

    private fun card(parent: LinearLayout): LinearLayout =
        column().apply {
            setPadding(dp(14), dp(10), dp(14), dp(12))
            background = shape()
            parent.addView(this, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = dp(12) })
        }

    private fun button(
        label: String,
        primary: Boolean = false,
        enabled: Boolean = true,
        action: () -> Unit,
    ) =
        Button(this).apply {
            text = label
            isAllCaps = false
            textSize = 14f
            minHeight = dp(44)
            minimumHeight = dp(44)
            setPadding(dp(12), dp(8), dp(12), dp(8))
            setTextColor(if (primary) Color.WHITE else Color.BLACK)
            background = shape(if (primary) Color.BLACK else Color.WHITE)
            isEnabled = enabled
            alpha = if (enabled) 1f else .45f
            setOnClickListener { action() }
            layoutParams =
                LinearLayout.LayoutParams(-1, -2).apply {
                    topMargin = dp(6)
                    bottomMargin = dp(3)
                }
        }

    private fun field(hint: String, value: String = "", password: Boolean = false) =
        EditText(this).apply {
            this.hint = hint
            setText(value)
            isSingleLine = true
            textSize = 16f
            setPadding(dp(12), dp(10), dp(12), dp(10))
            background = shape()
            inputType =
                if (password) InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                else InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            layoutParams =
                LinearLayout.LayoutParams(-1, dp(52)).apply {
                    topMargin = dp(6)
                    bottomMargin = dp(8)
                }
        }

    private fun render() {
        if (isFinishing || isDestroyed || modal) return
        val offset = scroll?.scrollY ?: 0
        val unfinishedScan = scanner?.text?.toString().orEmpty()
        frame.removeAllViews()
        scanner = null
        val heading = row().apply { setPadding(dp(16), dp(8), dp(16), dp(6)) }
        heading.addView(text("Pack Склад", 22f, true), LinearLayout.LayoutParams(0, -2, 1f))
        heading.addView(
            button("⚙", enabled = !controller.busy && !controller.printing) { settings() },
            LinearLayout.LayoutParams(dp(48), dp(44)),
        )
        frame.addView(heading)
        if (controller.api == null) {
            loginView()
            return
        }
        if (controller.bootstrap == null) {
            val body = column().apply { setPadding(dp(16), dp(14), dp(16), dp(14)) }
            body.addView(
                text(
                    controller.message.ifEmpty { "Подключаемся к панели…" },
                    color = if (controller.error) red else muted,
                )
            )
            body.addView(
                button("Повторить подключение", enabled = !controller.busy) { controller.connect() }
            )
            frame.addView(body)
            return
        }
        if (foreground) hardware.start()
        frame.addView(
            text(
                    "${controller.user.text("login")} · ${if(controller.busy)"Обработка…" else "Подключено"}",
                    12f,
                    color = muted,
                )
                .apply { setPadding(dp(16), 0, dp(16), dp(4)) }
        )
        scannerPanel()
        scanner?.setText(unfinishedScan)
        val body = column().apply { setPadding(dp(16), dp(12), dp(16), dp(16)) }
        scroll =
            ScrollView(this).apply {
                isFillViewport = true
                addView(body)
            }
        frame.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))
        if (controller.message.isNotEmpty())
            card(body)
                .addView(text(controller.message, color = if (controller.error) red else green))
        if (controller.pending != null)
            body.addView(
                button("Повторить прежний запрос", true, !controller.busy) { controller.retry() }
            )
        if (controller.section == "pack") pack(body) else returns(body)
        if (controller.printerMessage.isNotEmpty())
            card(body).addView(text(controller.printerMessage, color = muted))
        val nav =
            row().apply {
                setPadding(dp(12), dp(6), dp(12), dp(6))
                setBackgroundColor(Color.WHITE)
            }
        for ((section, title) in listOf("pack" to "Сборка", "returns" to "Возвраты")) if (
            section in controller.user.strings("sections")
        )
            nav.addView(
                button(
                    title,
                    controller.section == section,
                    !controller.busy && controller.pending == null,
                ) {
                    controller.switchSection(section)
                },
                LinearLayout.LayoutParams(0, dp(48), 1f).apply {
                    marginStart = dp(4)
                    marginEnd = dp(4)
                },
            )
        frame.addView(nav)
        scroll?.post { scroll?.scrollTo(0, offset) }
        scanner?.post {
            if (!modal) {
                scanner?.requestFocus()
                (getSystemService(INPUT_METHOD_SERVICE) as InputMethodManager)
                    .hideSoftInputFromWindow(scanner?.windowToken, 0)
            }
        }
    }

    private fun loginView() {
        val body = column().apply { setPadding(dp(20), dp(20), dp(20), dp(20)) }
        val saved = vault.get("login-preferences") ?: vault.get("auth")
        body.addView(text("Вход в панель", 24f, true))
        val address =
            field("Адрес панели: https://… или http://IP:8001", saved?.text("server") ?: "")
        val login = field("Логин", saved?.text("login", saved.obj("user").text("login")) ?: "")
        val password = field("Пароль", password = true)
        body.addView(address)
        body.addView(login)
        body.addView(password)
        if (controller.message.isNotEmpty()) body.addView(text(controller.message, color = red))
        body.addView(
            button(if (controller.busy) "Входим…" else "Войти", true, !controller.busy) {
                controller.login(
                    address.text.toString(),
                    login.text.toString(),
                    password.text.toString(),
                )
            }
        )
        body.addView(
            text(
                "Используйте учётную запись сотрудника панели v2. Пароль на устройстве не сохраняется.",
                12f,
                color = muted,
            )
        )
        frame.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(-1, 0, 1f),
        )
    }

    private fun scannerPanel() {
        val block = column().apply { setPadding(dp(16), dp(5), dp(16), dp(5)) }
        val hint =
            when {
                controller.section == "returns" &&
                    controller.returnId != null &&
                    !controller.receiptDone() -> "Сканируйте ШК возвращённого товара"
                controller.section == "returns" -> "Стикер отправления или возврата"
                controller.session?.obj("data")?.text("pending_unit_id")?.isNotEmpty() == true ->
                    "Сканируйте Честный знак"
                else -> "ШК товара или стикер отправления"
            }
        block.addView(
            text(
                if (controller.busy) "Обрабатываем запрос…" else "● Сканер готов",
                12f,
                color = if (controller.busy) muted else green,
            )
        )
        scanner =
            ScanField(this).apply {
                this.hint = hint
                textSize = 16f
                setPadding(dp(12), dp(12), dp(12), dp(12))
                background = shape()
                setOnKeyListener { _, key, event ->
                    if (key == KeyEvent.KEYCODE_ENTER && event.action == KeyEvent.ACTION_UP) {
                        val code = text.toString()
                        setText("")
                        receive(code, "keyboard")
                        true
                    } else false
                }
                setOnEditorActionListener { _, _, _ ->
                    val code = text.toString()
                    setText("")
                    receive(code, "keyboard")
                    true
                }
            }
        block.addView(scanner, LinearLayout.LayoutParams(-1, dp(58)))
        val actions = row()
        actions.addView(
            button("Камера", enabled = controller.pending == null) {
                camera.launch(Intent(this, CameraActivity::class.java))
            },
            LinearLayout.LayoutParams(0, dp(44), 1f),
        )
        actions.addView(
            button("Ввести код", enabled = !controller.busy && controller.pending == null) {
                input("Введите код", "") { receive(it, "manual") }
            },
            LinearLayout.LayoutParams(0, dp(44), 1f).apply { marginStart = dp(8) },
        )
        block.addView(actions)
        frame.addView(block)
    }

    private fun receive(raw: String, source: String) {
        if (!foreground || raw.isEmpty()) return
        if (modal) {
            scanTarget?.setText(raw)
            return
        }
        val now = android.os.SystemClock.elapsedRealtime()
        if (raw == lastCode && source != lastSource && now - lastAt < 250) return
        lastCode = raw
        lastSource = source
        lastAt = now
        scanner?.setText("")
        controller.scan(raw)
    }

    private fun account(parent: LinearLayout) {
        val accounts =
            controller.bootstrap?.obj("accounts")?.rows(controller.section) ?: emptyList()
        val selected = accounts.firstOrNull { it.text("id") == controller.account }
        parent.addView(
            button(
                selected?.let { "${market(it.text("marketplace"))} · ${it.text("title")}" }
                    ?: "Все кабинеты",
                enabled = !controller.busy && controller.pending == null,
            ) {
                modal = true
                AlertDialog.Builder(this)
                    .setTitle("Кабинет")
                    .setItems(
                        (listOf("Все кабинеты") +
                                accounts.map {
                                    "${market(it.text("marketplace"))} · ${it.text("title")}"
                                })
                            .toTypedArray()
                    ) { _, index ->
                        controller.setAccount(
                            if (index == 0) "" else accounts[index - 1].text("id")
                        )
                    }
                    .create()
                    .also {
                        it.setOnDismissListener {
                            modal = false
                            render()
                        }
                        it.show()
                    }
            }
        )
    }

    private fun pack(parent: LinearLayout) {
        val s = controller.session
        if (s == null) {
            account(parent)
            parent.addView(
                text(
                    "К сборке: ${controller.board.optInt("count")}    Собрано сегодня: ${controller.board.optInt("assembled")}",
                    16f,
                    true,
                )
            )
            parent.addView(
                button(
                    "Обновить заказы",
                    enabled = !controller.busy && controller.pending == null,
                ) {
                    controller.syncOrders()
                }
            )
            for (order in controller.board.rows("queue")) {
                val box = card(parent)
                box.addView(text(order.text("posting_number"), 18f, true))
                if (order.text("secondary_number").isNotEmpty())
                    box.addView(text(order.text("secondary_number"), 12f, color = muted))
                box.addView(
                    text(
                        "${market(order.text("marketplace"))} · ${order.text("account_title")}\n${order.text("warehouse")}",
                        13f,
                        color = muted,
                    )
                )
                box.addView(
                    text("Отгрузить до ${date(order.text("deadline"))}", 12f, color = muted)
                )
                for (item in order.rows("items")) product(
                    box,
                    item,
                    item.optInt("quantity", 1).toString() + " шт.",
                )
                val occupied = order.optBoolean("busy") && !order.optBoolean("mine")
                box.addView(
                    button(
                        if (occupied) "Собирает другой сотрудник" else "Открыть сборку",
                        enabled = !occupied && !controller.busy && controller.pending == null,
                    ) {
                        controller.openShipment(order.text("id"))
                    }
                )
            }
            if (controller.board.rows("queue").isEmpty())
                parent.addView(text("Заказов к сборке нет", color = muted))
            return
        }
        parent.addView(text(s.text("posting_number"), 24f, true))
        parent.addView(
            text(
                "${s.text("market_title")} · ${s.text("account_title")}\n${s.text("warehouse")}",
                13f,
                color = muted,
            )
        )
        val status =
            when (s.text("status")) {
                "opening" -> "Проверяем состав"
                "scanning" -> "Сборка"
                "preparing" -> "Подтверждаем готовность"
                "ready" -> "Завершена"
                "blocked" -> "Требуется проверка"
                "expired" -> "Сеанс истёк"
                "stale" -> "Состав изменился"
                else -> "Отменена"
            }
        parent.addView(text("${s.optInt("scanned")} из ${s.optInt("need")} · $status", 18f, true))
        val data = s.obj("data")
        if (data.text("message").isNotEmpty())
            parent.addView(
                text(
                    data.text("message"),
                    color =
                        if (data.text("status") in listOf("error", "rejected", "blocked")) red
                        else muted,
                )
            )
        if (s.text("message").isNotEmpty()) parent.addView(text(s.text("message"), color = muted))
        val editable =
            s.text("status") == "scanning" && !controller.busy && controller.pending == null
        for (item in s.rows("items")) {
            val box = card(parent)
            product(box, item, "${item.optInt("scanned")} / ${item.optInt("need")}")
            val details = data.obj("items").obj(item.text("id"))
            if (details.optBoolean("cis") || item.optBoolean("marking_hint"))
                box.addView(
                    text(
                        "М · ${mark(details.text("mark_status"))}",
                        color = if (details.text("mark_status") == "accepted") green else muted,
                    )
                )
            val composition = item.obj("composition")
            for (part in composition.rows("parts")) box.addView(
                text(
                    "${part.text("name")} · ${part.optInt("scanned")} / ${part.optInt("need")}",
                    12f,
                    color = muted,
                )
            )
            for (unit in details.rows("units")) {
                if (unit.text("market_cis_message").isNotEmpty())
                    box.addView(
                        text(
                            unit.text("market_cis_message"),
                            12f,
                            color = if (unit.text("cis_status") == "rejected") red else muted,
                        )
                    )
                if (unit.optBoolean("gtd_required"))
                    box.addView(
                        button(
                            if (unit.optBoolean("gtd_omitted")) "ГТД: не указывать"
                            else "ГТД: ${unit.text("gtd").ifEmpty{"указать"}}",
                            enabled = editable && unit.optBoolean("scanned"),
                        ) {
                            gtd(unit)
                        }
                    )
                for (extra in unit.rows("extra")) box.addView(
                    button(
                        "${extra.text("field")}: ${extra.text("value").ifEmpty{"указать"}}",
                        enabled = editable,
                    ) {
                        input(
                            when (extra.text("field")) {
                                "rnpt" -> "РНПТ"
                                "weight" -> "Вес, г"
                                "imei" -> "IMEI"
                                else -> "Данные товара"
                            },
                            extra.text("value"),
                        ) { value ->
                            controller.assemblyAction(
                                "extra",
                                json(
                                    "unit_id" to unit.text("id"),
                                    "field" to extra.text("field"),
                                    "value" to value,
                                ),
                            )
                        }
                    }
                )
            }
        }
        if (s.obj("layout").optBoolean("editable"))
            parent.addView(
                button("Распределить по отправлениям", enabled = editable) {
                    layout(s.obj("layout"), s.rows("items"))
                }
            )
        parent.addView(
            button("Передать данные", enabled = editable) {
                controller.assemblyAction("check_data")
            }
        )
        val labelAllowed =
            s.text("status") == "ready" ||
                data.optBoolean("can_verify") && s.optInt("scanned") == s.optInt("need")
        for (label in s.rows("labels")) if (label.text("status") == "ready") {
            val box = card(parent)
            box.addView(text("Стикер ${label.text("posting_number")}", 15f, true))
            box.addView(
                button(
                    "Печать на XP-420B",
                    true,
                    labelAllowed &&
                        !controller.busy &&
                        !controller.printing &&
                        controller.pending == null,
                ) {
                    confirm(
                        "Повторить печать стикера? Автоматическая печать могла уже выполниться."
                    ) {
                        controller.printLabel(label)
                    }
                }
            )
            box.addView(
                button("Открыть / сохранить PDF", enabled = labelAllowed && !controller.busy) {
                    controller.pdf(label.text("url"))
                }
            )
        }
        if (s.rows("labels").any { it.text("status") == "failed" })
            parent.addView(
                button(
                    "Повторить получение стикера",
                    enabled = !controller.busy && controller.pending == null,
                ) {
                    controller.assemblyAction("retry_label")
                }
            )
        val terminal = s.text("status") in listOf("ready", "cancelled", "expired", "stale")
        if (terminal)
            parent.addView(
                button(
                    "Вернуться к очереди",
                    true,
                    !controller.busy && controller.pending == null,
                ) {
                    controller.leaveAssembly()
                }
            )
        else {
            parent.addView(
                button(
                    "Завершить без скана стикера",
                    enabled =
                        editable &&
                            data.optBoolean("can_verify") &&
                            s.optInt("scanned") == s.optInt("need"),
                ) {
                    confirm("Завершить сборку без скана стикера?") {
                        controller.assemblyAction("complete")
                    }
                }
            )
            parent.addView(
                button(
                    "Отменить сборку",
                    enabled = !controller.busy && controller.pending == null,
                ) {
                    controller.assemblyAction("cancel")
                }
            )
        }
    }

    private fun returns(parent: LinearLayout) {
        account(parent)
        val tabs = row()
        val counters = controller.returns.obj("preview").obj("counters")
        for ((tab, title) in
            listOf("pickup" to "К выдаче", "acceptance" to "Приемка возвратов")) tabs.addView(
            button(
                "$title ${counters.optInt(tab)}",
                controller.returnTab == tab,
                !controller.busy && controller.pending == null,
            ) {
                controller.setReturnTab(tab)
            },
            LinearLayout.LayoutParams(0, -2, 1f).apply { marginEnd = dp(4) },
        )
        parent.addView(tabs)
        val current = controller.act
        if (current != null) {
            parent.addView(
                text(
                    "Акт №${current.optInt("sequence")} · ${current.text("account_title")}",
                    20f,
                    true,
                )
            )
            parent.addView(
                text(
                    "Отмечено ${current.optInt("marked")} из ${current.optInt("total")}",
                    16f,
                    true,
                )
            )
            val receipt = controller.returnId
            val lines =
                current.rows("lines").filter { receipt == null || it.text("return_id") == receipt }
            if (receipt != null)
                parent.addView(
                    text(
                        if (controller.receiptDone()) "Возврат принят. Сканируйте следующий стикер"
                        else "Сканируйте ШК товара",
                        color = green,
                    )
                )
            for (line in lines) {
                val box = card(parent)
                box.addView(text(line.text("posting_number"), 15f, true))
                box.addView(text(line.text("name"), 16f, true))
                box.addView(
                    text(
                        "Артикул ${line.text("article")} · ${line.optInt("scanned")} / ${line.optInt("quantity")}",
                        13f,
                        color = muted,
                    )
                )
                box.addView(
                    text(
                        when (line.text("decision")) {
                            "accepted" -> "Принят"
                            "rejected" -> "Не принят"
                            else -> "Ожидает скана"
                        },
                        color = if (line.text("decision") == "accepted") green else muted,
                    )
                )
                if (current.text("confirmed_at").isEmpty())
                    box.addView(
                        button(
                            "Отметка / комментарий",
                            enabled = !controller.busy && controller.pending == null,
                        ) {
                            lineDialog(line)
                        }
                    )
            }
            if (current.optBoolean("can_confirm") && current.text("confirmed_at").isEmpty())
                parent.addView(
                    button(
                        "Подтвердить акт",
                        true,
                        !controller.busy && controller.pending == null,
                    ) {
                        confirm(
                            "Подтвердить акт? ЧЗ возвращённых товаров будет отвязан по правилам панели."
                        ) {
                            controller.changeAct("confirm")
                        }
                    }
                )
            parent.addView(
                button("PDF акта", enabled = !controller.busy) {
                    controller.pdf("/returns/acts/${current.text("id")}/document.pdf")
                }
            )
            parent.addView(
                button(
                    "К списку возвратов",
                    enabled = !controller.busy && controller.pending == null,
                ) {
                    controller.leaveAct()
                }
            )
            return
        }
        parent.addView(
            button(
                "Дата: ${controller.day}",
                enabled = !controller.busy && controller.pending == null,
            ) {
                pickDay()
            }
        )
        parent.addView(
            button("Обновить возвраты", enabled = !controller.busy && controller.pending == null) {
                controller.syncReturns()
            }
        )
        if (controller.returnTab == "pickup") {
            parent.addView(
                button("Лист получения PDF", enabled = !controller.busy) {
                    controller.pdf(
                        "/returns/trip.pdf" +
                            if (controller.account.isNotEmpty()) "?account_id=${controller.account}"
                            else ""
                    )
                }
            )
            for (record in controller.returns.obj("pickup").rows("items")) {
                val box = card(parent)
                box.addView(text(record.text("posting_number"), 18f, true))
                box.addView(
                    text(
                        "${market(record.text("marketplace"))} · ${record.text("account_title")}",
                        13f,
                        color = muted,
                    )
                )
                for (item in record.rows("items")) product(
                    box,
                    item,
                    "${item.optInt("quantity",1)} шт.",
                )
                box.addView(text(record.text("status_label"), color = green))
                box.addView(
                    text(
                        "${record.text("place")}\nЗабрать до ${date(record.text("pickup_until"))}",
                        12f,
                        color = muted,
                    )
                )
            }
            if (controller.returns.obj("pickup").rows("items").isEmpty())
                parent.addView(text("Возвратов к выдаче нет", color = muted))
            val listing = controller.returns.obj("pickup")
            val page = listing.optInt("page", 1)
            val pages = listing.optInt("pages", 1)
            if (pages > 1) {
                parent.addView(text("Страница $page из $pages", color = muted))
                if (page > 1)
                    parent.addView(
                        button("Предыдущие возвраты", enabled = !controller.busy) {
                            controller.setReturnsPage(page - 1)
                        }
                    )
                if (page < pages)
                    parent.addView(
                        button("Следующие возвраты", enabled = !controller.busy) {
                            controller.setReturnsPage(page + 1)
                        }
                    )
            }
        } else {
            val preview = controller.returns.obj("preview")
            parent.addView(
                text(
                    "К составлению актов: ${preview.optInt("acts")} · Возвратов: ${preview.optInt("count")}",
                    16f,
                    true,
                )
            )
            parent.addView(
                button(
                    "Составить акт",
                    true,
                    !controller.busy && controller.pending == null && preview.optInt("count") > 0,
                ) {
                    controller.createActs()
                }
            )
            for (act in controller.returns.rows("acts")) card(parent).apply {
                addView(
                    text("Акт №${act.optInt("sequence")} · ${act.text("account_title")}", 17f, true)
                )
                addView(
                    text(
                        "${act.text("day")} · Отмечено ${act.optInt("marked")} из ${act.optInt("total")}",
                        13f,
                        color = muted,
                    )
                )
                addView(
                    button(
                        "Открыть акт",
                        enabled = !controller.busy && controller.pending == null,
                    ) {
                        controller.openAct(act.text("id"))
                    }
                )
            }
            for (record in controller.returns.obj("review").rows("items")) card(parent).apply {
                addView(
                    text(
                        "${record.text("posting_number")} · Требуется подтверждение получения",
                        15f,
                        true,
                    )
                )
                addView(
                    button(
                        "Подтвердить получение",
                        enabled = !controller.busy && controller.pending == null,
                    ) {
                        confirm("Этот возврат фактически получен?") {
                            controller.confirmReceive(record)
                        }
                    }
                )
            }
        }
    }

    private fun product(parent: LinearLayout, item: JSONObject, quantity: String) {
        val block = row()
        val image =
            ImageView(this).apply {
                background = shape(bg)
                scaleType = ImageView.ScaleType.FIT_CENTER
                contentDescription = item.text("name")
            }
        block.addView(image, LinearLayout.LayoutParams(dp(54), dp(72)).apply { marginEnd = dp(10) })
        ImageLoader.load(item.text("image_url"), image)
        val info = column()
        info.addView(text(item.text("name"), 15f, true))
        info.addView(text("Артикул ${item.text("article","—")} · $quantity", 12f, color = muted))
        val codes = item.strings("codes")
        if (codes.isNotEmpty()) info.addView(text(codes.joinToString(", "), 11f, color = muted))
        block.addView(info, LinearLayout.LayoutParams(0, -2, 1f))
        parent.addView(
            block,
            LinearLayout.LayoutParams(-1, -2).apply {
                topMargin = dp(6)
                bottomMargin = dp(6)
            },
        )
    }

    private fun input(title: String, value: String, done: (String) -> Unit) {
        val edit = field(title, value)
        modal = true
        scanTarget = edit
        val dialog =
            AlertDialog.Builder(this)
                .setTitle(title)
                .setView(edit)
                .setNegativeButton("Отмена", null)
                .setPositiveButton("Сохранить") { _, _ -> done(edit.text.toString()) }
                .create()
        dialog.setOnDismissListener {
            modal = false
            scanTarget = null
            render()
        }
        dialog.show()
        edit.requestFocus()
    }

    private fun confirm(message: String, done: () -> Unit) {
        modal = true
        AlertDialog.Builder(this)
            .setMessage(message)
            .setNegativeButton("Отмена", null)
            .setPositiveButton("Подтвердить") { _, _ -> done() }
            .create()
            .also {
                it.setOnDismissListener {
                    modal = false
                    render()
                }
                it.show()
            }
    }

    private fun gtd(unit: JSONObject) {
        modal = true
        val box = column().apply { setPadding(dp(18), dp(8), dp(18), dp(8)) }
        val edit = field("Номер ГТД", unit.text("gtd"))
        scanTarget = edit
        val absent =
            CheckBox(this).apply {
                text = "Не указывать"
                isChecked = unit.optBoolean("gtd_omitted")
                visibility =
                    if (unit.optBoolean("gtd_omission_allowed", true)) View.VISIBLE else View.GONE
                setOnCheckedChangeListener { _, checked -> edit.isEnabled = !checked }
            }
        edit.isEnabled = !absent.isChecked
        box.addView(edit)
        box.addView(absent)
        val dialog =
            AlertDialog.Builder(this)
                .setTitle("ГТД")
                .setView(box)
                .setNegativeButton("Отмена", null)
                .setPositiveButton("Передать данные", null)
                .create()
        dialog.setOnDismissListener {
            modal = false
            scanTarget = null
            render()
        }
        dialog.show()
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val omitted = absent.visibility == View.VISIBLE && absent.isChecked
            val value = edit.text.toString().trim()
            if (!omitted && value.isEmpty()) {
                edit.error = "Укажите ГТД или выберите «Не указывать»"
                return@setOnClickListener
            }
            controller.assemblyAction(
                "gtd",
                json(
                    "unit_id" to unit.text("id"),
                    "value" to if (omitted) "" else value,
                    "absent" to omitted,
                ),
            )
            dialog.dismiss()
        }
    }

    private fun lineDialog(line: JSONObject) {
        modal = true
        val box = column().apply { setPadding(dp(18), dp(6), dp(18), dp(6)) }
        val note = field("Комментарий", line.text("note"))
        val choice =
            Spinner(this).apply {
                adapter =
                    ArrayAdapter(
                        this@MainActivity,
                        android.R.layout.simple_spinner_dropdown_item,
                        arrayOf("Принят", "Не принят"),
                    )
                setSelection(if (line.text("decision") == "rejected") 1 else 0)
            }
        box.addView(choice)
        box.addView(note)
        AlertDialog.Builder(this)
            .setTitle("Отметка товара")
            .setView(box)
            .setNegativeButton("Отмена", null)
            .setPositiveButton("Сохранить") { _, _ ->
                controller.changeAct(
                    "mark",
                    json(
                        "line_id" to line.text("id"),
                        "decision" to
                            if (choice.selectedItemPosition == 0) "accepted" else "rejected",
                        "note" to note.text.toString(),
                    ),
                )
            }
            .create()
            .also {
                it.setOnDismissListener {
                    modal = false
                    render()
                }
                it.show()
            }
    }

    private fun pickDay() {
        val current = LocalDate.parse(controller.day)
        modal = true
        DatePickerDialog(
                this,
                { _, year, month, day ->
                    controller.setDay(LocalDate.of(year, month + 1, day).toString())
                },
                current.year,
                current.monthValue - 1,
                current.dayOfMonth,
            )
            .also { dialog ->
                dialog.datePicker.maxDate = System.currentTimeMillis()
                dialog.setOnDismissListener {
                    modal = false
                    render()
                }
                dialog.show()
            }
    }

    private fun layout(layout: JSONObject, items: List<JSONObject>) {
        val units = layout.rows("units")
        val original = layout.optJSONArray("groups") ?: return
        val choices =
            units
                .map { unit ->
                    (0 until original.length()).firstOrNull { i ->
                        val a = original.optJSONArray(i)
                        (0 until (a?.length() ?: 0)).any { a!!.optString(it) == unit.text("id") }
                    } ?: 0
                }
                .toMutableList()
        modal = true
        val box = column().apply { setPadding(dp(16), dp(6), dp(16), dp(6)) }
        for ((index, unit) in units.withIndex()) {
            box.addView(
                text(
                    items.firstOrNull { it.text("id") == unit.text("item_id") }?.text("name")
                        ?: "Товар ${index+1}",
                    14f,
                    true,
                )
            )
            val picker =
                Spinner(this).apply {
                    adapter =
                        ArrayAdapter(
                            this@MainActivity,
                            android.R.layout.simple_spinner_dropdown_item,
                            (1..units.size).map { "Отправление $it" },
                        )
                    setSelection(choices[index])
                    onItemSelectedListener =
                        object : AdapterView.OnItemSelectedListener {
                            override fun onNothingSelected(parent: AdapterView<*>?) {}

                            override fun onItemSelected(
                                parent: AdapterView<*>?,
                                view: View?,
                                position: Int,
                                id: Long,
                            ) {
                                choices[index] = position
                            }
                        }
                }
            box.addView(picker)
        }
        AlertDialog.Builder(this)
            .setTitle("Распределение товаров")
            .setView(ScrollView(this).apply { addView(box) })
            .setNegativeButton("Отмена", null)
            .setPositiveButton("Сохранить") { _, _ ->
                controller.saveLayout(
                    choices.indices
                        .groupBy { choices[it] }
                        .toSortedMap()
                        .values
                        .map { indexes -> indexes.map { units[it].text("id") } }
                )
            }
            .create()
            .also {
                it.setOnDismissListener {
                    modal = false
                    render()
                }
                it.show()
            }
    }

    private fun settings() {
        if (controller.busy || controller.printing) return
        modal = true
        val saved = vault.get("printer") ?: JSONObject()
        val box = column().apply { setPadding(dp(20), dp(8), dp(20), dp(12)) }
        box.addView(
            text(
                "${controller.user.text("login")}\nAndroid ${android.os.Build.VERSION.RELEASE} · ${android.os.Build.MODEL}\nПриложение ${BuildConfig.VERSION_NAME}",
                13f,
                color = muted,
            )
        )
        box.addView(text("XP-420B · прямая печать TSPL", 18f, true))
        val host = field("IP принтера, например 192.168.1.100", saved.text("host"))
        val port =
            field("Порт", saved.optInt("port", 9100).toString()).apply {
                inputType = InputType.TYPE_CLASS_NUMBER
            }
        val width =
            field("Ширина тестовой этикетки, мм", saved.optDouble("width", 58.0).toString()).apply {
                inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
            }
        val height =
            field("Высота тестовой этикетки, мм", saved.optDouble("height", 40.0).toString())
                .apply {
                    inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
                }
        val gap =
            field("Зазор этикеток, мм", saved.optDouble("gap", 2.0).toString()).apply {
                inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
            }
        val automatic =
            CheckBox(this).apply {
                text = "Автопечать при сборке"
                isChecked = saved.optBoolean("automatic", true)
            }
        for (view in listOf(host, port, width, height, gap, automatic)) box.addView(view)
        box.addView(
            text(
                "Телефон/ТСД и принтер должны быть в одной локальной сети. Рабочий размер стикера задаётся в настройках панели. PDF актов А4 открывается отдельно.",
                12f,
                color = muted,
            )
        )
        fun save(): Boolean {
            val p = port.text.toString().toIntOrNull()
            val w = width.text.toString().replace(',', '.').toDoubleOrNull()
            val h = height.text.toString().replace(',', '.').toDoubleOrNull()
            val g = gap.text.toString().replace(',', '.').toDoubleOrNull()
            if (
                p == null ||
                    p !in 1..65535 ||
                    w == null ||
                    w !in 20.0..108.0 ||
                    h == null ||
                    h !in 10.0..300.0 ||
                    g == null ||
                    g !in 0.0..10.0
            ) {
                Toast.makeText(this, "Проверьте порт и размер этикетки", Toast.LENGTH_LONG).show()
                return false
            }
            vault.put(
                "printer",
                json(
                    "host" to host.text.toString().trim(),
                    "port" to p,
                    "width" to w,
                    "height" to h,
                    "gap" to g,
                    "automatic" to automatic.isChecked,
                ),
            )
            return true
        }
        val dialog =
            AlertDialog.Builder(this)
                .setTitle("Настройки приложения")
                .setView(ScrollView(this).apply { addView(box) })
                .setNegativeButton("Закрыть", null)
                .setNeutralButton("Тест печати", null)
                .setPositiveButton("Сохранить", null)
                .create()
        box.addView(
            button(
                "Выйти из панели",
                enabled = controller.api != null && controller.pending == null,
            ) {
                dialog.dismiss()
                controller.logout()
            }
        )
        dialog.setOnDismissListener {
            modal = false
            render()
        }
        dialog.show()
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            if (save()) dialog.dismiss()
        }
        dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener {
            if (save()) {
                dialog.dismiss()
                controller.testPrinter()
            }
        }
    }

    private fun openPdf(file: File) {
        val uri = FileProvider.getUriForFile(this, "$packageName.files", file)
        try {
            startActivity(
                Intent(Intent.ACTION_VIEW)
                    .setDataAndType(uri, "application/pdf")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            )
        } catch (_: Exception) {
            try {
                startActivity(
                    Intent.createChooser(
                        Intent(Intent.ACTION_SEND)
                            .setType("application/pdf")
                            .putExtra(Intent.EXTRA_STREAM, uri)
                            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION),
                        "Сохранить / открыть PDF",
                    )
                )
            } catch (_: Exception) {
                Toast.makeText(this, "Установите приложение для открытия PDF", Toast.LENGTH_LONG)
                    .show()
            }
        }
    }

    private fun back() {
        if (controller.busy || controller.pending != null) return
        if (controller.act != null) {
            controller.leaveAct()
            return
        }
        if (controller.session != null) {
            if (
                controller.session!!.text("status") in
                    listOf("ready", "cancelled", "expired", "stale")
            )
                controller.leaveAssembly()
            else confirm("Отменить сборку?") { controller.assemblyAction("cancel") }
            return
        }
        finish()
    }

    private fun date(value: String) =
        try {
            OffsetDateTime.parse(value)
                .atZoneSameInstant(ZoneId.of("Europe/Moscow"))
                .format(DateTimeFormatter.ofPattern("dd.MM.yyyy HH:mm")) + " МСК"
        } catch (_: Exception) {
            value.ifEmpty { "—" }
        }

    private fun market(value: String) =
        when (value) {
            "ozon" -> "Ozon"
            "yandex" -> "Яндекс Маркет"
            "avito" -> "Авито"
            else -> value
        }

    private fun mark(value: String) =
        when (value) {
            "accepted" -> "ЧЗ принят"
            "rejected" -> "ЧЗ отклонён"
            else -> "Проверка ЧЗ"
        }
}
