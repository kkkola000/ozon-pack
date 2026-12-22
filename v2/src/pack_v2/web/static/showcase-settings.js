(() => {
  const form = document.querySelector("#showcase-settings");
  const toggle = () => {
    document.querySelector("#store-children").hidden =
      form.elements.mode.value === "single";
  };
  form.elements.mode.addEventListener("change", toggle);
  toggle();
  form.elements.namedItem("remove")?.addEventListener("click", (e) => {
    if (!confirm("Удалить витрину и отключить ссылку?")) e.preventDefault();
  });
  document
    .querySelector("#copy-store")
    ?.addEventListener("click", async (e) => {
      const link = document.querySelector("#store-link").href;
      const button = e.currentTarget;
      try {
        await navigator.clipboard.writeText(link);
        button.textContent = "Ссылка скопирована";
      } catch {
        prompt("Ссылка на витрину", link);
      }
    });
})();
