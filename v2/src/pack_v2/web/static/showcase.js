(() => {
  const $ = (id) => document.getElementById(id),
    esc = (s) =>
      String(s)
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;"),
    rub = (n) => n.toLocaleString("ru-RU") + " ₽";
  const icon =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 3h3l3 13h12l2-9H6"/><circle cx="10" cy="20" r="1"/><circle cx="19" cy="20" r="1"/></svg>';
  const symbol = path => `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${path}"/></svg>`;
  const token = location.hash.slice(1),
    app = $("app"),
    cart = new Map();
  let shop,
    pin = "",
    costs = null,
    page = 1,
    sort = "name",
    dir = 1;
  const filters = {
    tab: "0",
    q: "",
    supplier: "",
    base: "",
    group: "",
    stock: "",
    max: "",
    size: "20",
  };
  const price = (v) => (v == null ? "—" : rub(v));
  async function send(action, pin = "") {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 30000);
    try {
      const response = await fetch("/showcase", {
        signal: controller.signal,
        method: "POST",
        credentials: "omit",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          token,
          action,
          pin,
          cart: Object.fromEntries(cart),
          ...(action === "excel" && {base: filters.base, tab: Number(filters.tab)}),
        }),
      });
      if (!response.ok)
        throw Error(
          (await response.json().catch(() => ({}))).error ||
            "Витрина недоступна",
        );
      return await (action === "excel" ? response.blob() : response.json());
    } catch (error) {
      if (controller.signal.aborted)
        throw Error("Сервер не ответил за 30 секунд.");
      if (error instanceof TypeError)
        throw Error("Не удалось подключиться к серверу.");
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }
  const narrow = matchMedia("(max-width: 950px)");
  const defaults = {...filters};
  const fields = new Map();
  const sorts = [
    ["name", "Название А → Я", "Название Я → А"],
    ["qty", "Сначала меньше остаток", "Сначала больше остаток"],
    ["price", "Сначала дешевле", "Сначала дороже"],
  ];
  function closeMenus() {
    for (const button of app.querySelectorAll(".picker [aria-expanded=true]")) {
      button.setAttribute("aria-expanded", "false");
      button.nextElementSibling.hidden = true;
    }
  }
  document.addEventListener("click", e => {
    if (!e.target.closest(".picker")) closeMenus();
  });
  document.addEventListener("keydown", e => {
    const open = app.querySelector(".picker [aria-expanded=true]");
    if (open && e.key === "Escape") {
      e.preventDefault();
      closeMenus();
      open.focus();
    }
  });
  narrow.addEventListener("change", () => {
    if ($("basket")) list();
  });

  function controls(root, state, update) {
    root.innerHTML = [...fields].map(([id, {label}]) =>
      `<div class="picker"><label for="${id}">${label}</label>
      <button id="${id}" aria-expanded="false" aria-controls="options-${id}"></button>
      <div id="options-${id}" class="choices" hidden></div></div>`
    ).join("") + `<label>Цена до, ₽<input id="max" type="number" inputmode="decimal" min="0" step="any" value="${esc(state.max)}"></label>`;
    $("max").oninput = e => {
      if (!e.target.validity.valid) return;
      state.max = e.target.value;
      update();
    };
    for (const [id, {options}] of fields) {
      const trigger = $(id), menu = trigger.nextElementSibling;
      const paint = () => {
        trigger.innerHTML = `<span>${esc(options.get(state[id]))}</span>`;
      };
      paint();
      trigger.onclick = () => {
        const opening = menu.hidden;
        closeMenus();
        if (!opening) return;
        menu.replaceChildren();
        for (const [value, label] of options) {
          const option = document.createElement("button");
          option.textContent = label;
          option.setAttribute("aria-pressed", state[id] === value);
          option.onclick = () => {
            state[id] = value;
            closeMenus();
            paint();
            update();
            trigger.focus();
          };
          menu.append(option);
        }
        trigger.setAttribute("aria-expanded", "true");
        menu.hidden = false;
        if (narrow.matches) menu.scrollIntoView({block:"nearest"});
      };
    }
  }
  function panel(title, content) {
    const d = $("panel");
    d.innerHTML = `<header><h2 id="panel-title">${title}</h2><button aria-label="Закрыть">×</button></header>${content}`;
    d.querySelector("button").onclick = () => d.close();
    d.onclose = () => d.replaceChildren();
    d.showModal();
  }
  function filterPanel() {
    const draft = {...filters};
    panel("Фильтры", '<div id="draft"></div><div class="actions"><button id="reset">Сбросить</button><button class="black" id="apply"></button></div>');
    const refresh = () => $("apply").textContent = "Показать · " + matching(draft).length;
    controls($("draft"), draft, refresh);
    refresh();
    $("reset").onclick = () => reset(false);
    $("apply").onclick = () => {
      if (!$("max").reportValidity()) return;
      Object.assign(filters, draft);
      $("panel").close();
      reloadRows();
    };
  }
  function sortPanel() {
    panel("Сортировка", '<div class="choices"></div>');
    for (const [key, asc, desc] of sorts) {
      for (const direction of [1,-1]) {
        const option = document.createElement("button");
        option.textContent = direction === 1 ? asc : desc;
        option.setAttribute("aria-pressed", sort === key && dir === direction);
        option.onclick = () => {
          sort = key;
          dir = direction;
          $("panel").close();
          reloadRows();
        };
        $("panel").lastElementChild.append(option);
      }
    }
  }
  function reset(search) {
    Object.assign(filters, defaults, {size:filters.size, q:search ? "" : filters.q, tab:filters.tab});
    page = 1;
    list();
  }
  function reloadRows() {
    page = 1;
    rows();
  }
  function chips() {
    const active = [...fields.keys(), "max"].filter(id => id !== "tab" && filters[id]);
    $("openFilters").innerHTML = symbol("M3 7h6m4 0h8M3 17h11m4 0h3M9 4v6M17 14v6") + "Фильтры" + (active.length ? " · " + active.length : "");
    $("chips").replaceChildren();
    if (sort !== "name" || dir !== 1) active.push("sort");
    for (const id of active) {
      const chip = document.createElement("button");
      const label = id === "sort" ? sorts.find(row => row[0] === sort)[dir === 1 ? 1 : 2]
        : id === "max" ? "До " + rub(+filters.max) : filters[id];
      chip.textContent = label + " ×";
      chip.onclick = () => {
        if (id === "sort") {sort = "name"; dir = 1;}
        else filters[id] = "";
        page = 1;
        list();
      };
      $("chips").append(chip);
    }
  }
  function list() {
    pin = "";
    costs = null;
    const options = (fn) =>
      [...new Set(shop.products.flatMap(fn).filter(Boolean))].sort();
    const bases = options((p) => p.bases.map((b) => b.name));
    fields.clear();
    const add = (key, label, values, first) => fields.set(key, {label, options:
      new Map(first ? [["", first], ...values.map(v => [v,v])] : values.map((v,i) => [String(i),v]))});
    if (shop.tabs.length) add("tab", "Витрина", shop.tabs);
    if (bases.length > 1) add("base","База 1С",bases,"Все базы");
    add("supplier","Поставщик",options(p=>p.supplier),"Все поставщики");
    add("group","Группа номенклатуры",options(p=>p.groups),"Все группы");
    add("stock","Остаток 1С",["В наличии","Без остатка"],"Любой");
    app.innerHTML = `<header><div><small>Витрина</small><h1>${esc(shop.title)}</h1></div><button id="basket" class="black">${icon} Корзина · <span id="count"></span></button></header>
 <section class="filters"><label><span>Поиск</span><input id="q" type="search" aria-label="Поиск" placeholder="Название или артикул" value="${esc(filters.q)}"></label>
 <div id="desktop"></div>
 <div class="actions mobile"><button id="openFilters">Фильтры</button><button id="openSort">${symbol("M7 20V4l-4 4m4-4 4 4m6-4v16l4-4m-4 4-4-4")}Сортировка</button></div></section>
 <div id="chips"></div><div class="mobile muted" id="summary"></div>
 <dialog id="panel" aria-labelledby="panel-title"></dialog>
 <button class="mobile black" id="cartBar" hidden></button>
 <section class="sheet"><table><thead><tr>${[
   ["name", "Товар"],
   ["qty", "Остаток"],
   ["price", "Цена"],
 ]
   .map(
     ([k, label]) =>
       `<th><button data-sort="${k}">${label} <span id="sort-${k}"></span></button></th>`,
   )
   .join(
     "",
   )}<th>В корзине</th></tr></thead><tbody id="rows"></tbody></table></section><div class="row" id="pager"></div>`;
    $("basket").onclick = basket;
    $("cartBar").onclick = basket;
    $("openFilters").onclick = filterPanel;
    $("openSort").onclick = sortPanel;
    $("q").oninput = e => { filters.q = e.target.value; reloadRows(); };
    if (!narrow.matches) {
      controls($("desktop"), filters, reloadRows);
      $("desktop").insertAdjacentHTML("beforeend", '<button id="reset">Сбросить</button>');
      $("reset").onclick = () => reset(true);
    }
    for (const b of document.querySelectorAll("[data-sort]"))
      b.onclick = () => {
        dir = sort === b.dataset.sort ? -dir : 1;
        sort = b.dataset.sort;
        page = 1;
        rows();
      };
    rows();
  }
  function product(p) {
    const photo = p.image.startsWith("https://")
      ? `<img loading="lazy" alt="" referrerpolicy="no-referrer" src="${esc(p.image)}">`
      : "—";
    return `<td><div class="product"><div class="photo">${photo}</div><div><b>${esc(p.name)}</b><div class="muted">Артикул · ${esc(p.article || "—")}${p.article ? ` <button class="copy" aria-label="Копировать артикул" data-article="${esc(p.article)}">⧉</button>` : ""}</div><div class="muted">${esc(p.supplier || "Артикул поставщика")} · ${esc(p.sku || "—")}</div></div></div></td>`;
  }
  function stockRows(p) {
    return p.bases.map((base, index) => {
      const text = esc(base.name) + ": " + (base.qty == null ? "—" : base.qty + " шт.");
      if (!base.warehouses.length) return `<b class="stock-line">${text}</b>`;
      const id = "stock-" + p.key + "-" + index;
      const parts = base.warehouses.map(([name, qty]) =>
        `<div><span>${esc(name)}</span><b>${qty} шт.</b></div>`
      ).join("");
      return `<button class="stock-line" popovertarget="${id}">${text}</button>
        <div class="stock-detail" id="${id}" popover><b>Остатки · ${esc(base.name)}</b>${parts}</div>`;
    }).join("") || "—";
  }
  function bindStockDetails() {
    for (const button of $("rows").querySelectorAll("button.stock-line")) {
      const tip = button.popoverTargetElement;
      if (!tip) continue;
      let timer;
      tip.ontoggle = () => {
        if (!tip.matches(":popover-open")) return;
        const rect = button.getBoundingClientRect();
        const width = tip.offsetWidth, height = tip.offsetHeight;
        let left = rect.right + 10, top = rect.top;
        if (left + width > innerWidth - 10) {
          left = rect.left - width - 10;
          if (left < 10) {
            left = 10;
            top = rect.bottom + height + 20 < innerHeight ? rect.bottom + 8 : rect.top - height - 8;
          }
        }
        tip.style.left = left + "px";
        tip.style.top = Math.max(8, Math.min(top, innerHeight - height - 8)) + "px";
      };
      for (const el of [button, tip]) {
        el.onpointerenter = (event) => {
          clearTimeout(timer);
          if (event.pointerType === "mouse") tip.showPopover();
        };
        el.onpointerleave = (event) => {
          if (event.pointerType === "mouse") timer = setTimeout(() => tip.hidePopover(), 180);
        };
      }
    }
  }
  function step(p) {
    return `<td><div class="step${cart.has(p.key) ? " selected" : ""}" data-key="${p.key}"><button aria-label="Уменьшить" data-d="-1">−</button><input aria-label="Количество" type="number" min="0" max="9999" value="${cart.get(p.key) || 0}"><button aria-label="Увеличить" data-d="1">+</button></div></td>`;
  }
  function total(items, fn) {
    return items.some(p => fn(p) == null) ? "—"
      : rub(items.reduce((sum,p) => sum + fn(p) * cart.get(p.key), 0));
  }
  function count() {
    const quantity = [...cart.values()].reduce((a,b) => a+b, 0);
    $("count").textContent = quantity;
    $("cartBar").hidden = !quantity;
    if (quantity && narrow.matches) {
      const items = shop.products.filter(p => cart.has(p.key));
      $("cartBar").innerHTML = `<span>В корзине · ${quantity} шт.</span><span>${total(items,p=>p.price)} →</span>`;
    }
  }
  function change(el, d) {
    const box = el.closest(".step"),
      input = box.querySelector("input"),
      key = box.dataset.key;
    const n = Math.max(0, Math.min(9999, Math.floor(+input.value) + d));
    if (n) cart.set(key, n);
    else cart.delete(key);
    input.value = n;
    box.classList.toggle("selected", n > 0);
    try {
      sessionStorage.setItem("cart:" + token, JSON.stringify([...cart]));
    } catch {}
    if ($("count")) count();
    else basket();
  }
  app.addEventListener("click", (e) => {
    if (e.target.matches(".copy")) {
      const article = e.target.dataset.article;
      const fallback = () => window.prompt("Артикул", article);
      if (navigator.clipboard) navigator.clipboard.writeText(article).then(() => e.target.textContent = "✓", fallback);
      else fallback();
    }
    if (e.target.matches("[data-d]")) change(e.target, +e.target.dataset.d);
  });
  app.addEventListener("input", (e) => {
    if (e.target.matches(".step input"))
      e.target.closest(".step").classList.toggle("selected", e.target.valueAsNumber >= 1);
  });
  app.addEventListener("change", (e) => {
    if (e.target.matches(".step input")) change(e.target, 0);
  });
  function matching(f) {
    return shop.products
      .map((p) => {
        const bases = p.bases.filter(
          (b) => (!shop.tabs.length || b.tabs.includes(+f.tab)) && (!f.base || b.name === f.base),
        );
        const values = bases.map((b) => b.qty).filter((q) => q != null);
        return {
          ...p,
          bases,
          groups: bases.flatMap((b) => b.groups),
          qty: values.length ? Number(values.reduce((a, b) => a + b, 0).toFixed(8)) : null,
        };
      })
      .filter((p) => !f.base || p.bases.length)
      .filter(
        (p) =>
          (!shop.tabs.length || p.tabs.includes(+f.tab)) &&
          (!f.group || p.groups.includes(f.group)) &&
          (!f.supplier || p.supplier === f.supplier) &&
          (!f.stock || (f.stock === "В наличии" ? p.qty > 0 : p.qty === 0)) &&
          (!f.max || (p.price != null && p.price <= +f.max)) &&
          [p.name, p.article, p.sku]
            .join(" ")
            .toLowerCase()
            .includes(f.q.trim().toLowerCase()),
      );
  }
  function rows() {
    count();
    for (const k of ["name", "qty", "price"])
      $("sort-" + k).textContent = k === sort ? (dir === 1 ? "↑" : "↓") : "⌄";
    chips();
    const size = +filters.size;
    const items = matching(filters)
      .sort((a, b) =>
        a[sort] == null || b[sort] == null
          ? Number(a[sort] == null) - Number(b[sort] == null)
          : dir *
            (sort === "name"
              ? a.name.localeCompare(b.name, "ru")
              : a[sort] - b[sort]),
      );
    $("summary").textContent = (shop.tabs[+filters.tab] ? shop.tabs[+filters.tab] + " · " : "") + "Товаров · " + items.length;
    $("rows").innerHTML =
      items
        .slice((page - 1) * size, page * size)
        .map(
          (p) =>
            `<tr>${product(p)}<td class="balance"><div>${stockRows(p)}</div><div class="supplier">${p.supplier ? esc(p.supplier + ": " + p.stock) : "Без сопоставления"}</div></td><td class="price"><b>${esc(p.label)}</b></td>${step(p)}</tr>`,
        )
        .join("") || '<tr><td colspan="4">Товары не найдены</td></tr>';
    bindStockDetails();
    const pages = Math.ceil(items.length / size);
    $("pager").innerHTML =
      "<span>Всего: " +
      items.length +
      '</span><label for="size">На странице</label><select id="size">' +
      [10, 20, 50, 100]
        .map((n) => `<option ${size === n ? "selected" : ""}>${n}</option>`)
        .join("") +
      "</select>" +
      [
        ...new Set(
          pages <= 5
            ? [1, 2, 3, 4, 5]
            : [1, page - 1, page, page + 1, page + 2, pages],
        ),
      ]
        .filter((n) => n > 0 && n <= pages)
        .map(
          (n) => `<button class="${n === page ? "black" : ""}">${n}</button>`,
        )
        .join("");
    $("size").onchange = (e) => {
      filters.size = e.target.value;
      page = 1;
      rows();
    };
    $("pager").onclick = (e) => {
      if (e.target.matches("button")) {
        page = +e.target.textContent;
        rows();
        scrollTo(0, 0);
      }
    };
  }
  function basket() {
    const items = shop.products.filter((p) => cart.has(p.key));
    app.innerHTML =
      `<header><div><small>${esc(shop.title)}</small><h1>Корзина</h1></div><button id="back">← К товарам</button></header>` +
      (items.length
        ? `
 <section class="row">${costs ? '<button id="hide">Скрыть себестоимость</button>' : '<form class="row" id="unlock"><input id="pin" type="password" autocomplete="off" required maxlength="4" pattern="[0-9]{4}" inputmode="numeric" placeholder="Код ••••"><button>Показать себестоимость</button></form>'}
 <span id="err" role="alert"></span><div class="right"><h2>Итого · ${total(items, (p) => p.price)}</h2>${costs ? '<div class="muted">Себестоимость · ' + total(items, (p) => costs[p.key]) + "</div>" : ""}</div>
 <button id="clear-cart">Очистить корзину</button>
 <button class="black" id="download">↓ Скачать таблицу</button></section>
 <section class="sheet cart"><table><thead><tr><th>Товар</th><th>Цена</th>${costs ? "<th>Себестоимость за шт.</th>" : ""}<th>Количество</th><th>Сумма</th></tr></thead><tbody>${items.map((p) => `<tr>${product(p)}<td data-title="Цена">${esc(p.label)}</td>${costs ? '<td data-title="Себестоимость">' + price(costs[p.key]) + "</td>" : ""}${step(p)}<td data-title="Сумма"><b>${p.price == null ? "—" : rub(p.price * cart.get(p.key))}</b></td></tr>`).join("")}</tbody></table></section>`
        : "<section>Корзина пуста</section>");
    $("back").onclick = list;
    if (!items.length) return;
    $("clear-cart").onclick = () => {
      cart.clear();
      costs = null;
      pin = "";
      try {
        sessionStorage.removeItem("cart:" + token);
      } catch {}
      basket();
    };
    const err = $("err");
    if (costs)
      $("hide").onclick = () => {
        pin = "";
        costs = null;
        basket();
      };
    else
      $("unlock").onsubmit = async (e) => {
        e.preventDefault();
        const code = $("pin").value;
        try {
          const reply = await send("cost", code);
          if (!err.isConnected) return;
          costs = reply;
          pin = code;
          basket();
        } catch (ex) {
          err.textContent = ex.message;
        }
      };
    $("download").onclick = async () => {
      try {
        const blob = await send("excel", pin),
          a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "Корзина.xlsx";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      } catch (ex) {
        err.textContent = ex.message;
      }
    };
  }
  window.addEventListener("hashchange", () => location.reload());
  if (!token) {
    app.textContent =
      "Откройте полную ссылку на витрину, включая часть после #.";
    return;
  }
  function load() {
    app.textContent = "Загрузка…";
    send("list")
      .then((result) => {
        shop = result;
        try {
          const saved = new Map(
            JSON.parse(sessionStorage.getItem("cart:" + token) || "[]"),
          );
          for (const { key } of shop.products) {
            const n = saved.get(key);
            if (Number.isInteger(n) && n > 0 && n <= 9999) cart.set(key, n);
          }
        } catch {}
        document.title = shop.title;
        list();
      })
      .catch((e) => {
        const retry = document.createElement("button");
        retry.textContent = "Повторить";
        retry.onclick = load;
        app.textContent = (e.message || "Не удалось открыть витрину.") + " ";
        app.append(retry);
      });
  }
  load();
})();
