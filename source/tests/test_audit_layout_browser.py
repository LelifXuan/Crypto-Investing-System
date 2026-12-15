"""First paint and actual SVG text layout regressions from the UX audit."""

from playwright.sync_api import expect, sync_playwright
from test_context_evidence_browser import install
from test_workbench_browser_contract import BASE_URL, capture_workbench


def test_context_first_content_waits_for_layout_styles():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install(page, {})
        pending = []
        page.route("**/market_context/context.css", lambda route: pending.append(route))
        page.goto(BASE_URL + "/context", wait_until="domcontentloaded")
        expect(page.locator('link[href*="market_context/context.css"]')).to_be_attached()
        expect(page.locator(".mc-root")).to_have_count(0)
        assert pending
        pending[0].fulfill(response=pending[0].fetch())
        expect(page.locator(".mc-observations")).to_be_visible()
        assert page.locator(".mc-observations").evaluate("e=>getComputedStyle(e).display") == "grid"
        capture_workbench(page, "context-styled-first-content")
        browser.close()


def test_structure_annotation_keeps_decimal_price_intact():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.goto(BASE_URL + "/knowledge-page", wait_until="domcontentloaded")
        result = page.evaluate("""async () => {
          const {layoutStructureLabels}=await import('/static/pages/structureLabels.js');
          const ns='http://www.w3.org/2000/svg';
          const svg=document.createElementNS(ns,'svg');
          svg.setAttribute('viewBox','0 0 800 500'); svg.style.width='800px';
          document.querySelector('#page-root').replaceChildren(svg);
          for(const [i,text] of ['较长通道中轴 56,712.99','近期通道中轴 54,996.02'].entries()) {
            const label=document.createElementNS(ns,'text');
            label.textContent=text; label.style.fontSize='12px';
            label.dataset.structureAnnotation=''; label.dataset.anchorY=String(250+i*2);
            svg.append(label);
          }
          layoutStructureLabels(svg,{x:50,y:30,width:610,height:430});
          return [...svg.querySelectorAll('text')].map(e=>({
            lines:[...e.querySelectorAll('tspan')].map(s=>s.textContent),
            box:{x:e.getBBox().x,y:e.getBBox().y,width:e.getBBox().width,height:e.getBBox().height}
          }));
        }""")
        for row, price in zip(result, ("56,712.99", "54,996.02"), strict=True):
            assert any(price in line for line in row["lines"]), row
            assert row["box"]["x"] + row["box"]["width"] <= 792
        assert result[0]["box"]["y"] + result[0]["box"]["height"] < result[1]["box"]["y"]
        capture_workbench(page, "structure-complete-price-labels")
        browser.close()
