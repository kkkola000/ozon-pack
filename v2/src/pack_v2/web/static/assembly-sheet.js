/* A4 uses the browser print dialog; label printer profiles remain independent. */
(() => {
  const button = document.querySelector('[data-print-sheet]');
  let printed = false;
  const print = () => { printed = true; window.print(); };
  button.addEventListener('click', print);
  // Missing/slow marketplace photos must never prevent printing the picking list.
  const images = [...document.images].map(image => image.complete ? Promise.resolve() : new Promise(resolve => {
    image.addEventListener('load', resolve, {once:true});
    image.addEventListener('error', resolve, {once:true});
  }));
  Promise.race([Promise.all(images), new Promise(resolve => setTimeout(resolve, 5000))])
    .then(() => { if (!printed && document.querySelector('tbody tr')) print(); });
})();
