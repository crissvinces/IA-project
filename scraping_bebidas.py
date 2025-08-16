# -*- coding: utf-8 -*-
import os, re, time, math, requests, pandas as pd
from urllib.parse import urlparse
from slugify import slugify

# ============ CONFIG ============
START_URL = "https://www.frecuento.com/categorias/bebidas/15076/productos/"
PAGE_TEMPLATE = (
    "https://www.frecuento.com/categorias/bebidas/15076/productos/"
    "?category=15076&brand=&price__gt=&price__lt=&variants=&attributes="
    "&order_by=&page={page}&stock=true"
)
CATEGORY   = "bebida"
PER_PAGE   = 48
OUT_CSV    = "productos_bebidas.csv"
IMG_DIR    = "imgs_bebidas"
DOWNLOAD_IMAGES = True
DELAY      = 1.5        # súbelo si tu red/PC es lenta (1.6–1.8)
MAX_TICKS  = 1800       # tope de scrolls por página
HEADLESS   = False      # primero visible; luego puedes poner True
UA         = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
# =================================

os.makedirs(IMG_DIR, exist_ok=True)

# ---- Selenium setup ----
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

def build_driver():
    opts = Options()
    if HEADLESS: opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox"); opts.add_argument("--disable-gpu")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--window-size=1366,900")
    opts.add_argument(f"--user-agent={UA}")
    # anti-automation mínimo
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    drv = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=opts)
    drv.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument",
        {"source":"Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"})
    drv.set_page_load_timeout(60)
    return drv

# ---- helpers robustos ----
WAIT_GRID_CSS = ".item-container-product, .ps-product, .ts-product"

DISMISS_COOKIES_JS = r"""
(() => {
  const clickables = Array.from(document.querySelectorAll('button, a'));
  for (const el of clickables) {
    const t = (el.textContent || '').trim().toLowerCase();
    if (/acept|entend|ok|cerrar/.test(t)) { try { el.click(); return true; } catch(e){} }
  }
  return false;
})()
"""

FIND_SCROLL_PARENT_JS = r"""
(() => {
  const first = document.querySelector(".item-container-product") 
             || document.querySelector(".ps-product") 
             || document.querySelector(".ts-product");
  function parent(el){
    let n = el;
    while(n){
      const s = getComputedStyle(n);
      if ((s.overflowY==='auto'||s.overflowY==='scroll') && n.scrollHeight>n.clientHeight) return n;
      n = n.parentElement;
    }
    return document.scrollingElement || document.body;
  }
  return first ? parent(first) : (document.scrollingElement || document.body);
})()
"""

SCROLL_TICK_JS = r"""
(el => { (el||document.scrollingElement||document.body).scrollTop += Math.max(500,(el||document.scrollingElement||document.body).clientHeight); })(arguments[0]);
"""

# lee directamente de CADA CARD en la página (sin abrir ficha)
HARVEST_CARDS_JS = r"""
(() => {
  const cards = document.querySelectorAll(".item-container-product, .ps-product, .ts-product");
  const out = [];
  cards.forEach(c => {
    const a = c.querySelector("a[href^='/']"); if (!a) return;
    const img = c.querySelector("img");
    let name = "";
    if (img && img.getAttribute("alt")) name = img.getAttribute("alt").trim();
    if (!name && a.getAttribute("title")) name = a.getAttribute("title").trim();
    if (!name) {
      const t = c.querySelector(".ps-product-info, .ps-product__title, .product-title");
      if (t) name = t.textContent.trim();
    }
    const src = img ? (img.getAttribute("src") || img.getAttribute("data-src") || "") : "";
    out.push({href: a.href || "", name, src});
  });
  return out;
})()
"""

# a veces la grilla tarda; esperamos a que se pinte y además al texto "1 - 48"
def wait_grid_ready(driver):
    WebDriverWait(driver, 25).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, WAIT_GRID_CSS))
    )
    # intenta cerrar cookies si hay
    try: driver.execute_script(DISMISS_COOKIES_JS)
    except: pass
    # espera a que aparezca "1 - 48" en el texto de la página (si existe)
    try:
        WebDriverWait(driver, 10).until(
            lambda d: "1 - 48" in d.find_element(By.TAG_NAME, "body").text
        )
    except: pass

def clean_name(s):
    s = re.sub(r"\s+", " ", (s or "").strip())
    s = re.sub(r"\s*-\s*foto\s*\d+\s*$", "", s, flags=re.I)
    return s

def collect_page_cards(driver, want=PER_PAGE):
    wait_grid_ready(driver)
    container = driver.execute_script(FIND_SCROLL_PARENT_JS)
    seen_urls, rows = set(), []
    stagnation, last = 0, 0

    for _ in range(MAX_TICKS):
        items = driver.execute_script(HARVEST_CARDS_JS) or []
        for it in items:
            href = (it.get("href") or "").strip().rstrip("/")
            if not href or href in seen_urls: 
                continue
            name = clean_name(it.get("name") or "")
            if not name: 
                continue
            img_url = (it.get("src") or "").strip()
            seen_urls.add(href)
            rows.append({
                "texto_etiqueta": name,
                "categoria": CATEGORY,
                "source_url": href,
                "image_url": img_url
            })

        if len(rows) >= want:
            break

        driver.execute_script(SCROLL_TICK_JS, container)
        time.sleep(DELAY)

        if len(rows) == last:
            stagnation += 1
        else:
            stagnation, last = 0, len(rows)
        if stagnation >= 35:  # ~35*DELAY s sin nuevos elementos
            break
    return rows

def extract_total_products(driver):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(driver.page_source, "lxml")
    txt = soup.get_text(" ", strip=True)
    m = re.search(r"de\s+(\d+)\s+productos", txt, flags=re.I)
    return int(m.group(1)) if m else 0

def download_image(url, name):
    if not url: return ""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=45)
        r.raise_for_status()
        ext = os.path.splitext(urlparse(url).path)[1] or ".jpg"
        if len(ext) > 5: ext = ".jpg"
        fname = f"{slugify(name)[:90]}{ext}"
        path = os.path.join(IMG_DIR, fname)
        with open(path, "wb") as f: f.write(r.content)
        return path
    except:
        return ""

def main():
    driver = build_driver()
    all_rows, seen_global = [], set()
    try:
        # Página 1 (la base que ya te funcionó)
        driver.get(START_URL); time.sleep(DELAY)
        rows = collect_page_cards(driver, want=PER_PAGE)
        total = extract_total_products(driver) or 0
        pages = max(1, math.ceil(total / PER_PAGE)) if total else 1
        print(f"Página 1 -> recogidos {len(rows)} | total={total} | páginas estimadas={pages}")

        for r in rows:
            if r["source_url"] in seen_global: 
                continue
            seen_global.add(r["source_url"])
            r["image_file"] = download_image(r["image_url"], r["texto_etiqueta"]) if DOWNLOAD_IMAGES else ""
            all_rows.append(r)

        # Páginas 2..N (misma lógica)
        for p in range(2, pages + 1):
            url = PAGE_TEMPLATE.format(page=p)
            driver.get(url); time.sleep(DELAY)
            rows = collect_page_cards(driver, want=PER_PAGE)
            print(f"Página {p} -> recogidos {len(rows)}")
            for r in rows:
                if r["source_url"] in seen_global: 
                    continue
                seen_global.add(r["source_url"])
                r["image_file"] = download_image(r["image_url"], r["texto_etiqueta"]) if DOWNLOAD_IMAGES else ""
                all_rows.append(r)
    finally:
        driver.quit()

    pd.DataFrame(all_rows, columns=["texto_etiqueta","categoria","source_url","image_url","image_file"])\
        .to_csv(OUT_CSV, index=False, encoding="utf-8")
    print(f"\nListo. Guardados {len(all_rows)} productos en {OUT_CSV} y carpeta {IMG_DIR}/")

if __name__ == "__main__":
    main()
