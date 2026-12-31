(() => {
  const root = document.documentElement;
  const assets = new URL("products/", document.currentScript.src);
  const rate = Number(document.currentScript.dataset.rate);
  const photos = new Set(window.shopPhotoIds || []);
  const won = value => Math.round((Number(value) + Number.EPSILON) * rate).toLocaleString("ko-KR") + "원";
  function picture(container, id) {
    if (!photos.has(String(id)) || container.dataset.photoId === String(id)) return;
    container.dataset.photoId = String(id);
    const photo = new Image();
    photo.alt = "";
    photo.loading = "lazy";
    photo.decoding = "async";
    photo.className = "shop-photo";
    photo.onload = () => container.classList.add("has-photo");
    photo.onerror = () => photo.remove();
    photo.src = new URL(id + ".webp", assets);
    container.append(photo);
  }
  window.shopDisplay = { won, picture, rate };
  const button = document.querySelector("#theme-toggle");
  const apply = dark => {
    root.classList.toggle("night", dark);
    if (button) {
      button.setAttribute("aria-label", dark ? "라이트 모드" : "다크 모드");
      button.setAttribute("aria-pressed", String(dark));
    }
  };
  apply(root.classList.contains("night"));
  button?.addEventListener("click", () => {
    const dark = !root.classList.contains("night");
    const change = () => {
      apply(dark);
      try { localStorage.setItem("shopTheme", dark ? "dark" : "light"); } catch {}
    };
    if (!document.startViewTransition || matchMedia("(prefers-reduced-motion: reduce)").matches) return change();
    const box = button.getBoundingClientRect();
    const x = box.left + box.width/2, y = box.top + box.height/2;
    const r = Math.hypot(Math.max(x, innerWidth-x), Math.max(y, innerHeight-y));
    document.startViewTransition(change).ready.then(() => {
      root.animate({clipPath: ["circle(0 at " + x+"px "+y+"px)", "circle("+r+"px at "+x+"px "+y+"px)"]},
        {duration:420,easing:"ease-out",pseudoElement:"::view-transition-new(root)"});
    }).catch(() => apply(dark));
  });
  const banner = document.querySelector(".shop-edit");
  if (!banner) return;
  const slides = [...banner.querySelectorAll(".edit-slide")];
  let current = 0;
  function show(n) {
    current = (n + slides.length) % slides.length;
    slides.forEach((s,i) => s.hidden = i !== current);
    banner.dataset.slide = String(current);
    banner.querySelector("output").textContent = "0"+(current+1)+" / 0"+slides.length;
  }
  for (const slide of slides) {
    const img = slide.querySelector("img");
    img.onerror = () => {img.hidden=true;};
    img.src = new URL(img.dataset.id+".webp",assets);
  }
  banner.querySelectorAll("button").forEach(b=>b.onclick=()=>show(current+Number(b.value)));
  show(0);
})();
