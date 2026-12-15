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
    private var settingsOpen = false
    private var settingsBuilt = false
    private var settingsNotice = ""
    private var settingsFeedback: TextView? = null
    private val settingsActions = mutableListOf<View>()
    private val navItems = mutableListOf<Pair<String, View>>()
    private var marketplaceScroll = 0
    private var marketStrip: HorizontalScrollView? = null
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

    private fun iconButton(
        resource: Int,
        label: String,
        enabled: Boolean = true,
        action: () -> Unit,
    ) =
        ImageButton(this).apply {
            setImageResource(resource)
            setColorFilter(Color.rgb(30, 36, 44))
            background = shape()
            contentDescription = label
            isEnabled = enabled
            alpha = if (enabled) 1f else .45f
            setPadding(dp(10), dp(10), dp(10), dp(10))
            setOnClickListener { action() }
        }

    private fun bottomNavigation() {
        navItems.clear()
        val nav =
            row().apply {
                setPadding(dp(8), dp(4), dp(8), dp(3))
                setBackgroundColor(Color.WHITE)
            }
        val selected = if (settingsOpen) "settings" else controller.section
        for ((key, title, resource) in
            listOf(
                Triple("pack", "Сборка", R.drawable.ic_home),
                Triple("returns", "Возвраты", R.drawable.ic_returns),
                Triple("settings", "Настройки", R.drawable.ic_settings),
            )) {
            val active = key == selected
            val tab =
                column().apply {
                    gravity = Gravity.CENTER
                    contentDescription = title
                    tag = "nav-$key"
                    isSelected = active
                    isEnabled =
                        !controller.busy &&
                            controller.pending == null &&
                            (key == "settings" || key in controller.user.strings("sections"))
                    isClickable = true
                    isFocusable = true
                }
            val indicator =
                View(this).apply {
                    setBackgroundColor(if (active) Color.BLACK else Color.TRANSPARENT)
                }
            tab.addView(
                indicator,
                LinearLayout.LayoutParams(dp(22), dp(2)).apply { bottomMargin = dp(7) },
            )
            tab.addView(
                ImageView(this).apply {
                    setImageResource(resource)
                    setColorFilter(if (active) Color.BLACK else Color.rgb(137, 145, 156))
                    importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
                },
                LinearLayout.LayoutParams(dp(23), dp(23)),
            )
            tab.addView(
                text(title, 11f, active, if (active) Color.BLACK else Color.rgb(137, 145, 156))
                    .apply {
                        gravity = Gravity.CENTER
                        importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
                    },
                LinearLayout.LayoutParams(-1, -2),
            )
            tab.setOnClickListener {
                if (key == "settings") settings()
                else {
                    settingsOpen = false
                    settingsBuilt = false
                    controller.switchSection(key)
                }
            }
            nav.addView(tab, LinearLayout.LayoutParams(0, dp(62), 1f))
            navItems.add(key to tab)
        }
        frame.addView(nav)
    }

    private fun marketPicker() {
        val strip =
            HorizontalScrollView(this).apply {
                isHorizontalScrollBarEnabled = false
                tag = "market-strip"
                clipToPadding = false
            }
        val chips = row().apply { setPadding(dp(16), dp(10), dp(16), dp(8)) }
        val permitted = controller.bootstrap?.obj("accounts")?.rows(controller.section).orEmpty()
        for ((key, title) in
            listOf(
                "" to "Все",
                "ozon" to "Ozon",
                "yandex" to "Яндекс Маркет",
                "avito" to "Авито",
            )) {
            val ids =
                permitted
                    .filter { key.isEmpty() || it.text("marketplace") == key }
                    .map { it.text("id") }
                    .toSet()
            val count =
                if (controller.section == "pack")
                    controller.board
                        .rows("accounts")
                        .filter { it.text("id") in ids }
                        .sumOf { it.optInt("count") }
                else
                    controller.returns
                        .obj("preview")
                        .obj("account_counts")
                        .obj(if (controller.returnTab == "pickup") "pickup" else "acceptance")
                        .let { counts -> ids.sumOf { counts.optInt(it) } }
            val chip =
                button(
                        "$title  $count",
                        controller.market == key,
                        !controller.busy &&
                            controller.pending == null &&
                            (controller.section != "pack" || controller.session == null),
                    ) {
                        marketplaceScroll = strip.scrollX
                        controller.setMarket(key)
                    }
                    .apply {
                        tag = "market-$key"
                        isSelected = controller.market == key
                        contentDescription = title
                        textSize = 14f
                    }
            chips.addView(chip, LinearLayout.LayoutParams(-2, dp(42)).apply { marginEnd = dp(8) })
        }
        strip.addView(chips)
        frame.addView(strip, LinearLayout.LayoutParams(-1, dp(60)))
        marketStrip = strip
        strip.post { strip.scrollTo(marketplaceScroll, 0) }
    }

    private fun returnTabs() {
        val tabs = row().apply { setPadding(dp(16), dp(7), dp(16), 0) }
        val counters = controller.returns.obj("preview").obj("counters")
        for ((key, title) in listOf("pickup" to "К выдаче", "acceptance" to "Приемка возвратов")) {
            val active = controller.returnTab == key
            val tab =
                column().apply {
                    gravity = Gravity.CENTER
                    tag = "returns-$key"
                    isSelected = active
                    isClickable = true
                    isEnabled = !controller.busy && controller.pending == null
                    setOnClickListener { controller.setReturnTab(key) }
                }
            tab.addView(
                text(
                        "$title  ${counters.optInt(key)}",
                        12f,
                        active,
                        if (active) Color.BLACK else muted,
                    )
                    .apply { gravity = Gravity.CENTER },
                LinearLayout.LayoutParams(-1, dp(45)),
            )
            tab.addView(
                View(this).apply {
                    setBackgroundColor(if (active) Color.BLACK else Color.TRANSPARENT)
                },
                LinearLayout.LayoutParams(-1, dp(2)),
            )
            tabs.addView(tab, LinearLayout.LayoutParams(0, -2, 1f))
        }
        frame.addView(tabs)
    }

    private fun returnDateTools() {
        val block = column().apply { setPadding(dp(16), dp(8), dp(16), 0) }
        block.addView(text("Дата получения", 10f, color = muted))
        val controls = row()
        val label =
            try {
                LocalDate.parse(controller.day).format(DateTimeFormatter.ofPattern("dd.MM.yyyy"))
            } catch (_: Exception) {
                controller.day
            }
        val date =
            button(label, enabled = !controller.busy && controller.pending == null) { pickDay() }
                .apply {
                    setCompoundDrawablesRelativeWithIntrinsicBounds(
                        null,
                        null,
                        getDrawable(R.drawable.ic_calendar)?.apply {
                            setBounds(0, 0, dp(17), dp(17))
                        },
                        null,
                    )
                    textSize = 12f
                }
        controls.addView(date, LinearLayout.LayoutParams(0, dp(44), 1f).apply { marginEnd = dp(8) })
        controls.addView(
            button(
                    "Сформировать акт",
                    true,
                    !controller.busy &&
                        controller.pending == null &&
                        controller.returns.obj("preview").optInt("count") > 0,
                ) {
                    controller.createActs()
                }
                .apply { textSize = 12f },
            LinearLayout.LayoutParams(0, dp(44), 1.15f),
        )
        block.addView(controls)
        frame.addView(block)
    }

    private fun listHeading(
        parent: LinearLayout,
        title: String,
        count: String,
        subtitle: String,
        resource: Int,
        actionLabel: String,
        action: () -> Unit,
    ) {
        val heading = row().apply { setPadding(0, dp(5), 0, dp(9)) }
        val words = column()
        words.addView(text(if (count.isEmpty()) title else "$title  $count", 18f, true))
        if (subtitle.isNotEmpty()) words.addView(text(subtitle, 11f, color = muted))
        heading.addView(words, LinearLayout.LayoutParams(0, -2, 1f))
        val eligibleAccounts =
            MobileWorkspace.accounts(controller.bootstrap, controller.section, controller.market)
        if (eligibleAccounts.size > 1 && controller.act == null && controller.session == null)
            heading.addView(
                iconButton(
                    R.drawable.ic_filter,
                    "Выбрать кабинет",
                    !controller.busy && controller.pending == null,
                ) {
                    chooseAccount()
                },
                LinearLayout.LayoutParams(dp(38), dp(38)).apply { marginEnd = dp(6) },
            )
        heading.addView(
            iconButton(
                resource,
                actionLabel,
                !controller.busy && controller.pending == null,
                action,
            ),
            LinearLayout.LayoutParams(dp(40), dp(40)),
        )
        parent.addView(heading)
    }

    private fun emptyState(parent: LinearLayout, title: String, description: String) {
        val box = card(parent)
        box.setPadding(dp(18), dp(28), dp(18), dp(28))
        box.addView(text(title, 15f, true).apply { gravity = Gravity.CENTER })
        box.addView(text(description, 12f, color = muted).apply { gravity = Gravity.CENTER })
    }

    private fun queuePage(parent: LinearLayout) {
        val queue = MobileWorkspace.queue(controller.board, controller.market, controller.account)
        val subtitle =
            if (controller.account.isNotEmpty())
                controller.selectedAccounts().firstOrNull()?.text("title").orEmpty()
            else "Всего собрано сегодня: ${controller.board.optInt("assembled") }"
        listHeading(
            parent,
            "К сборке",
            queue.size.toString(),
            subtitle,
            R.drawable.ic_refresh,
            "Обновить заказы",
        ) {
            controller.syncOrders()
        }
        if (queue.isEmpty()) {
            emptyState(
                parent,
                "Заказов к сборке нет",
                "На выбранной площадке нет отправлений в очереди",
            )
            return
        }
        for (order in queue) {
            val box = card(parent)
            val top = row()
            val number = column()
            number.addView(text(order.text("posting_number"), 16f, true))
            if (order.text("secondary_number").isNotEmpty())
                number.addView(text(order.text("secondary_number"), 10f, color = muted))
            top.addView(number, LinearLayout.LayoutParams(0, -2, 1f))
            val occupied = order.optBoolean("busy") && !order.optBoolean("mine")
            top.addView(
                iconButton(
                    R.drawable.ic_arrow,
                    if (occupied) "Собирает другой сотрудник"
                    else "Открыть сборку ${order.text("posting_number")}",
                    !occupied && !controller.busy && controller.pending == null,
                ) {
                    controller.openShipment(order.text("id"), order.text("account_id"))
                },
                LinearLayout.LayoutParams(dp(36), dp(36)),
            )
            box.addView(top)
            box.addView(
                text(
                    "${market(order.text("marketplace"))} · ${order.text("account_title")}\nСклад ${order.text("warehouse")}",
                    11f,
                    color = muted,
                )
            )
            for (item in order.rows("items")) product(
                box,
                item,
                "${item.optInt("quantity",1)} шт.",
                compact = true,
            )
            val footer = row()
            footer.addView(
                text("Отгрузить до\n${date(order.text("deadline"))}", 10f, color = muted),
                LinearLayout.LayoutParams(0, -2, 1f),
            )
            val dispatch = order.text("state") == "awaiting_dispatch"
            footer.addView(
                text(
                        if (dispatch) "Ожидает отгрузки" else "Ожидает сборки",
                        10f,
                        color = if (dispatch) green else Color.rgb(66, 106, 171),
                    )
                    .apply {
                        background =
                            shape(
                                if (dispatch) Color.rgb(237, 245, 240) else Color.rgb(238, 243, 252)
                            )
                        setPadding(dp(7), dp(5), dp(7), dp(5))
                    }
            )
            box.addView(footer)
        }
    }

    private fun render() {
        if (isFinishing || isDestroyed || modal) return
        if (settingsOpen && settingsBuilt && controller.bootstrap != null) {
            updateSettingsStatus()
            return
        }
        val offset = scroll?.scrollY ?: 0
        val unfinishedScan = scanner?.text?.toString().orEmpty()
        marketStrip?.let { marketplaceScroll = it.scrollX }
        frame.removeAllViews()
        scanner = null
        marketStrip = null
        navItems.clear()
        if (controller.api == null) {
            settingsOpen = false
            settingsBuilt = false
            frame.addView(
                text("Pack Склад", 22f, true).apply { setPadding(dp(20), dp(14), dp(20), dp(10)) }
            )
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
        if (settingsOpen) {
            val heading = column().apply { setPadding(dp(16), dp(14), dp(16), dp(9)) }
            heading.addView(text("Настройки", 24f, true))
            heading.addView(text("Приложение и сетевой принтер", 12f, color = muted))
            frame.addView(heading)
        } else if (controller.section == "returns") {
            returnTabs()
            if (controller.act == null) {
                if (controller.returnTab == "acceptance") returnDateTools()
                marketPicker()
            }
            if (controller.returnTab == "acceptance") scannerPanel()
        } else {
            marketPicker()
            scannerPanel()
        }
        val body = column().apply { setPadding(dp(16), dp(7), dp(16), dp(16)) }
        scroll =
            ScrollView(this).apply {
                isFillViewport = true
                addView(body)
            }
        frame.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))
        if (settingsOpen) {
            settingsPage(body)
            settingsBuilt = true
        } else {
            if (controller.message.isNotEmpty())
                card(body)
                    .addView(text(controller.message, color = if (controller.error) red else green))
            if (controller.pending != null)
                body.addView(
                    button("Повторить прежний запрос", true, !controller.busy) {
                        controller.retry()
                    }
                )
            if (controller.section == "pack") pack(body) else returns(body)
            if (controller.printerMessage.isNotEmpty())
                card(body).addView(text(controller.printerMessage, color = muted))
        }
        bottomNavigation()
        scroll?.post { scroll?.scrollTo(0, if (settingsOpen) 0 else offset) }
        scanner?.setText(unfinishedScan)
        scanner?.post {
            if (!modal && !settingsOpen) {
                scanner?.requestFocus()
                (getSystemService(INPUT_METHOD_SERVICE) as InputMethodManager)
                    .hideSoftInputFromWindow(scanner?.windowToken, 0)
            }
        }
        if (controller.requestedAccountScan != null && !settingsOpen)
            frame.post { if (!modal && !isDestroyed) chooseAccount(forScan = true) }
    }

    private fun loginView() {
        val body = column().apply { setPadding(dp(20), dp(20), dp(20), dp(20)) }
        val saved = vault.get("login-preferences") ?: vault.get("auth")
        body.addView(text("Вход в панель", 24f, true))
        val address =
            field(
                "Адрес панели https://…",
                saved?.text("server")?.takeIf { it.startsWith("https://", ignoreCase = true) } ?: "",
            )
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
        val block = column().apply { setPadding(dp(16), dp(4), dp(16), dp(3)) }
        val hint =
            when {
                controller.section == "returns" &&
                    controller.returnId != null &&
                    !controller.receiptDone() -> "ШК возвращённого товара"
                controller.section == "returns" -> "Стикер отправления или возврата"
                controller.session?.obj("data")?.text("pending_unit_id")?.isNotEmpty() == true ->
                    "Сканируйте Честный знак"
                else -> "Товар или стикер отправления"
            }
        val fieldBox = FrameLayout(this)
        scanner =
            ScanField(this).apply {
                this.hint = hint
                contentDescription = "Поле скана"
                tag = "scan-field"
                textSize = 15f
                setPadding(dp(14), dp(12), dp(64), dp(12))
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
        fieldBox.addView(scanner, FrameLayout.LayoutParams(-1, dp(60)))
        val cameraButton =
            iconButton(R.drawable.ic_camera, "Сканировать камерой", controller.pending == null) {
                    camera.launch(Intent(this, CameraActivity::class.java))
                }
                .apply {
                    tag = "scan-camera"
                    background = shape(Color.rgb(242, 244, 245))
                }
        fieldBox.addView(
            cameraButton,
            FrameLayout.LayoutParams(dp(48), dp(48), Gravity.END or Gravity.CENTER_VERTICAL).apply {
                marginEnd = dp(6)
            },
        )
        block.addView(fieldBox, LinearLayout.LayoutParams(-1, dp(60)))
        val meta = row()
        meta.addView(
            text(
                if (controller.busy) "Обрабатываем запрос…" else "● Сканер готов",
                11f,
                color = if (controller.busy) muted else green,
            ),
            LinearLayout.LayoutParams(0, dp(32), 1f),
        )
        meta.addView(
            TextView(this).apply {
                text = "Ввести код"
                textSize = 11f
                gravity = Gravity.CENTER
                setTextColor(muted)
                isEnabled = !controller.busy && controller.pending == null
                setPadding(dp(8), 0, 0, 0)
                setOnClickListener { input("Введите код", "") { receive(it, "manual") } }
            },
            LinearLayout.LayoutParams(-2, dp(32)),
        )
        block.addView(meta)
        frame.addView(block)
    }

    private fun receive(raw: String, source: String) {
        if (!foreground || raw.isEmpty()) return
        if (settingsOpen) return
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
        parent.addView(
            iconButton(
                R.drawable.ic_filter,
                "Выбрать кабинет",
                !controller.busy && controller.pending == null,
            ) {
                chooseAccount()
            }
        )
    }

    private fun chooseAccount(forScan: Boolean = false) {
        if (modal) return
        val accounts =
            MobileWorkspace.accounts(controller.bootstrap, controller.section, controller.market)
        if (accounts.isEmpty()) {
            controller.cancelScanAccountChoice()
            return
        }
        val choices =
            if (forScan) accounts.map { "${market(it.text("marketplace"))} · ${it.text("title")}" }
            else
                listOf("Все кабинеты") +
                    accounts.map { "${market(it.text("marketplace"))} · ${it.text("title")}" }
        modal = true
        AlertDialog.Builder(this)
            .setTitle(if (forScan) "Выберите кабинет для скана" else "Кабинет")
            .setItems(choices.toTypedArray()) { _, index ->
                if (forScan) controller.chooseScanAccount(accounts[index].text("id"))
                else controller.setAccount(if (index == 0) "" else accounts[index - 1].text("id"))
            }
            .create()
            .also {
                it.setOnDismissListener {
                    if (forScan) controller.cancelScanAccountChoice()
                    modal = false
                    render()
                }
                it.show()
            }
    }

    private fun pack(parent: LinearLayout) {
        val s = controller.session
        if (s == null) {
            queuePage(parent)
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
        val current = controller.act
        if (current != null) {
            actPage(parent, current)
            return
        }
        if (controller.returnTab == "pickup") {
            val listing = controller.returns.obj("pickup")
            listHeading(
                parent,
                "К выдаче",
                listing.optInt("total").toString(),
                "Готовы к получению",
                R.drawable.ic_refresh,
                "Обновить возвраты",
            ) {
                controller.syncReturns()
            }
            parent.addView(button("Лист получения PDF", enabled = !controller.busy) { tripPdf() })
            for (record in listing.rows("items")) {
                val box = card(parent)
                box.addView(text(record.text("posting_number"), 16f, true))
                if (record.text("external_id").isNotEmpty())
                    box.addView(text(record.text("external_id"), 10f, color = muted))
                box.addView(
                    text(
                        "${market(record.text("marketplace"))} · ${record.text("account_title")}",
                        11f,
                        color = muted,
                    )
                )
                for (item in record.rows("items")) product(
                    box,
                    item,
                    "${item.optInt("quantity",1)} шт.",
                    compact = true,
                )
                box.addView(text(record.text("status_label"), 11f, color = green))
                box.addView(
                    text(
                        "${record.text("place")}\nЗабрать до ${date(record.text("pickup_until"))}",
                        10f,
                        color = muted,
                    )
                )
            }
            if (listing.rows("items").isEmpty())
                emptyState(
                    parent,
                    "Возвратов к выдаче нет",
                    "На выбранной площадке нет возвратов для получения",
                )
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
            val acts = controller.returns.rows("acts")
            listHeading(
                parent,
                "Акты",
                acts.size.toString(),
                "К формированию: ${controller.returns.obj("preview").optInt("acts")}",
                R.drawable.ic_refresh,
                "Обновить возвраты",
            ) {
                controller.syncReturns()
            }
            if (acts.isEmpty())
                emptyState(parent, "Актов пока нет", "Выберите дату и нажмите «Сформировать акт»")
            for (act in acts) {
                val box = card(parent)
                val top = row()
                top.addView(
                    text("Акт №${act.optInt("sequence")}", 16f, true),
                    LinearLayout.LayoutParams(0, -2, 1f),
                )
                top.addView(
                    iconButton(
                        R.drawable.ic_arrow,
                        "Открыть акт №${act.optInt("sequence")}",
                        !controller.busy && controller.pending == null,
                    ) {
                        controller.openAct(act.text("id"))
                    },
                    LinearLayout.LayoutParams(dp(36), dp(36)),
                )
                box.addView(top)
                box.addView(
                    text("${act.text("day")}\n${act.text("account_title")}", 11f, color = muted)
                )
                box.addView(
                    text(
                        "Отмечено ${act.optInt("marked")} из ${act.optInt("total")} · Не подтверждён",
                        11f,
                        color = muted,
                    )
                )
            }
            for (record in controller.returns.obj("review").rows("items")) card(parent).apply {
                addView(
                    text(
                        "${record.text("posting_number")} · Требуется подтверждение получения",
                        13f,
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

    private fun tripPdf() {
        fun open(account: String) =
            controller.pdf(
                "/returns/trip.pdf" + if (account.isNotEmpty()) "?account_id=$account" else ""
            )
        if (controller.market.isEmpty() || controller.account.isNotEmpty()) {
            open(controller.account)
            return
        }
        val accounts = controller.selectedAccounts()
        if (accounts.size == 1) {
            open(accounts.single().text("id"))
            return
        }
        if (accounts.isEmpty()) return
        modal = true
        AlertDialog.Builder(this)
            .setTitle("Кабинет для листа получения")
            .setItems(accounts.map { it.text("title") }.toTypedArray()) { _, index ->
                open(accounts[index].text("id"))
            }
            .setNegativeButton("Отмена", null)
            .setOnDismissListener {
                modal = false
                render()
            }
            .show()
    }

    private fun actPage(parent: LinearLayout, current: JSONObject) {
        listHeading(
            parent,
            "Акт №${current.optInt("sequence")}",
            "",
            "${current.text("day")} · ${current.text("account_title")}",
            R.drawable.ic_document,
            "PDF акта",
        ) {
            controller.pdf("/returns/acts/${current.text("id")}/document.pdf")
        }
        parent.addView(
            text(
                "Отмечено ${current.optInt("marked")} из ${current.optInt("total")}",
                12f,
                color = muted,
            )
        )
        val receipt = controller.returnId
        if (receipt == null) {
            for ((returnId, lines) in current.rows("lines").groupBy { it.text("return_id") }) {
                val box = card(parent)
                box.addView(text(lines.first().text("posting_number"), 16f, true))
                for (line in lines) box.addView(
                    text(
                        "${line.text("name")}\nАртикул ${line.text("article")} · ${line.optInt("quantity")} шт.",
                        13f,
                        true,
                    )
                )
                box.addView(
                    text(
                        if (lines.all { it.text("decision").isNotEmpty() }) "Обработан"
                        else "Ожидает приёмки",
                        11f,
                        color = if (lines.all { it.text("decision").isNotEmpty() }) green else muted,
                    )
                )
                box.addView(button("Товары возврата") { returnPreview(returnId, lines) })
            }
            parent.addView(
                text("Для приёмки отсканируйте стикер отправления или возврата", 12f, color = muted)
            )
        } else {
            parent.addView(
                text(
                    if (controller.receiptDone()) "Возврат обработан. Сканируйте следующий стикер"
                    else "Сканируйте ШК товара",
                    color = green,
                )
            )
            for (line in current.rows("lines").filter { it.text("return_id") == receipt }) {
                val box = card(parent)
                box.addView(text(line.text("posting_number"), 15f, true))
                box.addView(text(line.text("name"), 16f, true))
                box.addView(
                    text(
                        "Артикул ${line.text("article")} · ${line.optInt("scanned")} / ${line.optInt("quantity")}",
                        12f,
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
            parent.addView(
                button(
                    "К возвратам акта",
                    enabled = !controller.busy && controller.pending == null,
                ) {
                    controller.leaveReceipt()
                }
            )
        }
        if (current.optBoolean("can_confirm") && current.text("confirmed_at").isEmpty())
            parent.addView(
                button("Подтвердить акт", true, !controller.busy && controller.pending == null) {
                    confirm(
                        "Подтвердить акт? ЧЗ возвращённых товаров будет отвязан по правилам панели."
                    ) {
                        controller.changeAct("confirm")
                    }
                }
            )
        if (current.text("confirmed_at").isNotEmpty())
            parent.addView(text("Акт подтверждён", color = green))
        parent.addView(
            button("К списку актов", enabled = !controller.busy && controller.pending == null) {
                controller.leaveAct()
            }
        )
    }

    private fun returnPreview(id: String, lines: List<JSONObject>) {
        modal = true
        val body = column().apply { setPadding(dp(18), dp(8), dp(18), dp(10)) }
        body.addView(text(lines.firstOrNull()?.text("posting_number").orEmpty(), 16f, true))
        for (line in lines) body.addView(
            text(
                "${line.text("name")}\nАртикул ${line.text("article")} · ${line.optInt("quantity")} шт.",
                14f,
            )
        )
        AlertDialog.Builder(this)
            .setTitle("Товары возврата")
            .setView(ScrollView(this).apply { addView(body) })
            .setPositiveButton("Закрыть", null)
            .create()
            .also {
                it.setOnDismissListener {
                    modal = false
                    render()
                }
                it.show()
            }
    }

    private fun product(
        parent: LinearLayout,
        item: JSONObject,
        quantity: String,
        compact: Boolean = false,
    ) {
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
        info.addView(text(item.text("name"), if (compact) 13f else 15f, true))
        info.addView(text("Артикул ${item.text("article","—")} · $quantity", 12f, color = muted))
        val codes = item.strings("codes")
        if (codes.isNotEmpty() && !compact)
            info.addView(text(codes.joinToString(", "), 11f, color = muted))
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
        if (controller.busy || controller.pending != null) return
        settingsOpen = true
        settingsBuilt = false
        settingsNotice = ""
        scroll?.scrollTo(0, 0)
        render()
    }

    private fun settingsPage(parent: LinearLayout) {
        settingsActions.clear()
        val about = card(parent)
        about.addView(text(controller.user.text("login"), 16f, true))
        about.addView(text("● Подключено к панели v2", 11f, color = green))
        val box = card(parent)
        box.addView(text("Принтер XP-420B", 17f, true))
        box.addView(text("Прямая печать по локальной сети", 12f, color = muted))
        val saved = vault.get("printer") ?: JSONObject()
        fun setting(
            target: LinearLayout,
            label: String,
            value: String,
            numeric: Boolean = false,
        ): EditText {
            target.addView(text(label, 11f, color = muted))
            return field(label, value).apply {
                if (numeric)
                    inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
                target.addView(this)
            }
        }
        val host = setting(box, "IP-адрес принтера", saved.text("host"))
        val port = setting(box, "Порт", saved.optInt("port", 9100).toString(), true)
        val paper = row()
        val left = column()
        val right = column()
        paper.addView(left, LinearLayout.LayoutParams(0, -2, 1f).apply { marginEnd = dp(8) })
        paper.addView(right, LinearLayout.LayoutParams(0, -2, 1f))
        box.addView(paper)
        val width =
            setting(
                left,
                "Ширина тестовой этикетки, мм",
                saved.optDouble("width", 58.0).toString(),
                true,
            )
        val height =
            setting(
                right,
                "Высота тестовой этикетки, мм",
                saved.optDouble("height", 40.0).toString(),
                true,
            )
        val gap = setting(box, "Зазор этикеток, мм", saved.optDouble("gap", 2.0).toString(), true)
        val automatic =
            Switch(this).apply {
                text = "Автопечать при сборке"
                textSize = 13f
                isChecked = saved.optBoolean("automatic", true)
                setPadding(0, dp(10), 0, dp(10))
            }
        box.addView(automatic)
        fun save(): Boolean {
            val h = host.text.toString().trim()
            val p = port.text.toString().toIntOrNull()
            val w = width.text.toString().replace(',', '.').toDoubleOrNull()
            val heightValue = height.text.toString().replace(',', '.').toDoubleOrNull()
            val g = gap.text.toString().replace(',', '.').toDoubleOrNull()
            if (
                h.contains('/') ||
                    h.contains(':') ||
                    h.any { it.isWhitespace() } ||
                    p == null ||
                    p !in 1..65535 ||
                    w == null ||
                    w !in 20.0..108.0 ||
                    heightValue == null ||
                    heightValue !in 10.0..300.0 ||
                    g == null ||
                    g !in 0.0..10.0
            ) {
                settingsNotice = "Проверьте IP, порт и размер этикетки"
                updateSettingsStatus()
                return false
            }
            return try {
                vault.put(
                    "printer",
                    json(
                        "host" to h,
                        "port" to p,
                        "width" to w,
                        "height" to heightValue,
                        "gap" to g,
                        "automatic" to automatic.isChecked,
                    ),
                )
                true
            } catch (e: Exception) {
                settingsNotice = e.message ?: "Не удалось сохранить настройки"
                updateSettingsStatus()
                false
            }
        }
        val actions = row()
        val test =
            button("Тест печати", enabled = !controller.printing) {
                if (save()) {
                    settingsNotice = "Отправляем тест…"
                    controller.testPrinter()
                }
            }
        val saveButton =
            button("Сохранить", true, !controller.printing) {
                if (save()) {
                    settingsNotice = "Настройки сохранены"
                    updateSettingsStatus()
                }
            }
        actions.addView(test, LinearLayout.LayoutParams(0, -2, 1f).apply { marginEnd = dp(8) })
        actions.addView(saveButton, LinearLayout.LayoutParams(0, -2, 1f))
        box.addView(actions)
        settingsActions.add(test)
        settingsActions.add(saveButton)
        settingsFeedback = text(settingsNotice, 12f, color = muted)
        box.addView(settingsFeedback)
        box.addView(
            text(
                "ТСД и принтер должны быть в одной сети. Размер рабочей этикетки задаётся в панели.",
                11f,
                color = muted,
            )
        )
        card(parent)
            .addView(
                text(
                    "О приложении\nPack Склад ${BuildConfig.VERSION_NAME}\nAndroid ${android.os.Build.VERSION.RELEASE} · ${android.os.Build.MODEL}",
                    13f,
                    color = muted,
                )
            )
        parent.addView(
            button("Выйти из панели", enabled = controller.pending == null) { controller.logout() }
        )
    }

    private fun updateSettingsStatus() {
        if (!controller.printing && settingsNotice == "Отправляем тест…")
            settingsNotice = controller.printerMessage
        settingsFeedback?.text = settingsNotice.ifEmpty { controller.printerMessage }
        for (view in settingsActions) view.isEnabled = !controller.printing
        for ((section, view) in navItems) view.isEnabled =
            !controller.busy &&
                controller.pending == null &&
                (section == "settings" || section in controller.user.strings("sections"))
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
        if (settingsOpen) {
            settingsOpen = false
            settingsBuilt = false
            render()
            return
        }
        if (controller.act != null) {
            if (controller.returnId != null) controller.leaveReceipt() else controller.leaveAct()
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
