"""E2E contra la aplicación real en Docker.

    docker compose up -d --build --wait
    uv run --with pytest --with playwright pytest e2e

En local usa un navegador instalado con BROWSER_CHANNEL=msedge; en el CI, el Chromium de Playwright.
"""
import os
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, expect, sync_playwright

BASE = os.environ.get("BASE_URL", "http://localhost:8080")


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL") or None)
        yield browser.new_page(viewport={"width": 1360, "height": 1000})
        browser.close()


def send(page: Page, subject: str, body: str) -> None:
    page.goto(BASE)
    page.get_by_label("Tu nombre").fill("Ana Pérez")
    page.get_by_label("Asunto").fill(subject)
    page.get_by_label("¿Qué está pasando?").fill(body)
    page.get_by_role("button", name="Enviar solicitud").click()


def count(page: Page, node: str) -> int:
    return int(page.get_by_role("button", name=re.compile(node)).locator(".node-count").inner_text())


def test_solicitud_clara_se_aprueba_sola(page: Page):
    page.goto(BASE)
    expect(page.get_by_label("Lienzo de decisión")).to_be_visible()
    page.wait_for_load_state("networkidle")
    antes = count(page, "Aprobada sola")
    send(page, "Contraseña bloqueada E2E", "Mi cuenta está bloqueada desde ayer y no puedo entrar al sistema.")
    expect(page.locator(".flow-caption")).to_contain_text("aprobada sola")
    expect(page.locator(".flow-caption")).to_contain_text("sobre el umbral")
    # el contador sube cuando el punto llega a su rama
    expect(page.get_by_role("button", name=re.compile("Aprobada sola")).locator(".node-count")).to_have_text(str(antes + 1))


def test_umbral_simulado_no_cambia_nada_real(page: Page):
    aprobadas = page.get_by_role("button", name=re.compile("Aprobada sola")).locator(".node-count")
    page.goto(BASE)
    expect(aprobadas).not_to_have_text("0")  # necesita al menos una aprobada (la deja la prueba anterior)
    slider = page.get_by_label("Umbral de confianza")
    slider.focus()
    slider.press("End")  # 100 %: ninguna confianza del clasificador de reglas llega
    expect(page.locator(".flow-caption")).to_contain_text("más pasarían a revisión humana")
    expect(aprobadas).to_have_text("0")
    page.reload()  # la simulación vive en el navegador: al recargar vuelve la política real
    expect(page.locator(".n-pol .node-count")).to_have_text("75 %")
    expect(aprobadas).not_to_have_text("0")


def test_urgente_va_a_revision_y_una_persona_la_corrige(page: Page):
    send(page, "Urgente: VPN caída E2E", "La VPN está caída y todos en el equipo comercial perdieron la conexión.")
    expect(page.locator(".flow-caption")).to_contain_text("revisión humana")
    expect(page.locator(".flow-caption")).to_contain_text("Prioridad alta")

    page.goto(f"{BASE}/revision")
    page.get_by_role("button", name=re.compile("Urgente: VPN caída E2E")).first.click()
    page.get_by_label("Prioridad").select_option("media")
    page.get_by_label("Tu nombre").fill("Luis Gómez")
    page.get_by_role("button", name="Guardar corrección").click()
    expect(page.get_by_role("button", name=re.compile("Urgente: VPN caída E2E"))).to_have_count(0)

    page.goto(BASE)
    page.get_by_role("button", name=re.compile("Decisión humana")).click()
    page.get_by_role("button", name=re.compile("Urgente: VPN caída E2E")).first.click()
    detalle = page.get_by_role("dialog")
    expect(detalle).to_contain_text("Media (corregida)")
    expect(detalle).to_contain_text("Luis Gómez")


def test_evaluacion_compara_reglas_y_gemini(page: Page):
    page.goto(f"{BASE}/evaluacion")
    tabla = page.locator(".versus")
    expect(tabla).to_contain_text("Reglas por palabras clave")
    expect(tabla).to_contain_text("Gemini")
    expect(tabla).to_contain_text("9/10")
    expect(page.locator(".matrix")).to_have_count(2)


def test_prueba_tu_solicitud_sella_sin_guardar(page: Page):
    page.goto(BASE)
    page.wait_for_load_state("networkidle")
    total = lambda: page.request.get(f"{BASE}/api/metrics").json()["total"]  # noqa: E731
    recibidas = total()
    page.get_by_label("Describe el problema").fill("Urgente: la VPN no conecta y tengo reunión con un cliente.")
    page.get_by_role("button", name="Clasificar y sellar").click()
    ticket = page.locator(".print-ticket")
    expect(ticket).to_contain_text("Prioridad alta: siempre la revisa una persona")
    expect(ticket.locator(".stamp")).to_have_text("Por revisar")
    assert total() == recibidas  # no se guardó


# ---------- Carreras y fallos: la prueba controla las respuestas de la API ----------
def ticket(rid: int, **cambios) -> dict:
    return {
        "id": rid, "subject": f"Caso {rid}", "body": "Texto de la solicitud.", "requester": "Ana", "created_at": "2026-01-01T10:00:00",
        "status": "needs_review", "pred_category": "otro", "pred_priority": "media", "pred_summary": "", "pred_confidence": 0.0,
        "pred_reasoning": "", "classifier_version": "mock-keywords-v2", "classifier_failed": True, "policy_reason": "model_failed",
        "policy_threshold": 0.75, "final_category": None, "final_priority": None, "reviewer": None, "review_note": None,
        "reviewed_at": None, "due_at": f"2026-01-02T10:00:{rid % 60:02d}+00:00", "overdue": True, "work_state": "abierta",
        "team": "Mesa general", "assignee": None, "resolved_at": None, **cambios,
    }


@pytest.fixture()
def api(page: Page):
    """api(patrón, función): sustituye una ruta de la API; `función` recibe la ruta y devuelve el JSON (None = ya respondió)."""
    def mock(pattern: str, answer) -> None:
        def handle(route):
            data = answer(route)
            if data is not None:
                route.fulfill(json=data)
        page.route(re.compile(pattern), handle)

    page.goto("about:blank")
    yield mock
    page.unroute_all(behavior="ignoreErrors")


def evento(actor: str) -> list[dict]:
    return [{"at": "2026-01-01T10:00:00", "kind": "received", "actor": actor, "detail": {}}]


def test_el_historial_es_el_de_la_solicitud_elegida(page: Page, api):
    retenidas = []
    api(r"/api/requests\?", lambda r: [ticket(901), ticket(902)])
    api(r"/api/requests/901/events", lambda r: retenidas.append(r))
    api(r"/api/requests/902/events", lambda r: evento("Persona B"))
    page.goto(f"{BASE}/revision")
    page.get_by_role("button", name=re.compile("Caso 902")).click()
    historial = page.locator(".timeline")
    expect(historial).to_contain_text("Persona B")
    for r in retenidas:  # la respuesta lenta de la primera llega después
        r.fulfill(json=evento("Persona A"))
    page.wait_for_timeout(300)
    expect(historial).to_contain_text("Persona B")


def test_reclasificar_actualiza_el_formulario_y_el_historial(page: Page, api):
    hecho = []
    nueva = dict(pred_category="software", pred_priority="alta", pred_confidence=0.9, classifier_failed=False, policy_reason="sensitive_priority")
    api(r"/api/requests\?", lambda r: [ticket(901, **(nueva if hecho else {}))])
    api(r"/api/requests/901/events", lambda r: evento("Después" if hecho else "Antes"))
    api(r"/api/requests/901/reclassify", lambda r: hecho.append(1) or ticket(901, **nueva))
    page.goto(f"{BASE}/revision")
    page.get_by_role("button", name="Reclasificar").click()
    expect(page.get_by_label("Categoría")).to_have_value("software")
    expect(page.get_by_label("Prioridad")).to_have_value("alta")
    # Confirmar es confirmar: antes quedaba la clasificación de respaldo y se guardaba como corrección.
    expect(page.get_by_role("button", name="Confirmar clasificación")).to_be_visible()
    expect(page.locator(".timeline")).to_contain_text("Después")


def test_el_sello_cae_solo_en_la_solicitud_revisada(page: Page, api):
    api(r"/api/requests\?", lambda r: [ticket(901), ticket(902), ticket(903)])
    api(r"/api/requests/\d+/events", lambda r: evento("Ana"))
    api(r"/api/requests/901/review", lambda r: ticket(901, status="reviewed"))
    page.goto(f"{BASE}/revision")
    page.get_by_label("Tu nombre").fill("Bea")
    page.get_by_role("button", name="Confirmar clasificación").click()
    expect(page.locator(".stamp-drop")).to_be_visible()
    page.get_by_role("button", name=re.compile("Caso 903")).click()
    expect(page.locator("#detalle")).to_have_text("Caso 903")
    expect(page.locator(".stamp-drop")).to_have_count(0, timeout=300)
    page.wait_for_timeout(1200)  # al terminar la animación se recarga la cola
    expect(page.locator("#detalle")).to_have_text("Caso 903")


def test_si_otra_persona_la_tomo_el_tablero_se_actualiza(page: Page, api):
    tomada = []

    def tomar(route) -> None:
        tomada.append(1)
        route.fulfill(status=409, json={"detail": "Otra persona acaba de cambiar esta solicitud."})

    libre = dict(status="auto_approved")
    api(r"/api/requests\?", lambda r: [ticket(901, **libre, **(dict(work_state="en_curso", assignee="Luis") if tomada else {}))])
    api(r"/api/requests/901/work", tomar)
    page.goto(f"{BASE}/tablero")
    page.get_by_label("Tu nombre").fill("Bea")
    page.get_by_role("button", name="Tomar").click()
    expect(page.get_by_role("alert")).to_contain_text("Otra persona")
    expect(page.locator(".col-en_curso")).to_contain_text("A cargo de Luis")


def test_cerrar_los_avisos_con_su_boton_los_da_por_vistos(page: Page, api):
    aviso = {"id": 5000, "request_id": 1, "at": "2026-01-01T10:00:00", "kind": "triage", "message": "Aviso de prueba", "payload": {},
             "signature": None, "delivery": "simulado"}
    api(r"/api/notifications", lambda r: [aviso])
    page.goto(BASE)
    boton = page.get_by_role("button", name=re.compile("^Avisos"))
    expect(boton).to_contain_text("1 nuevos")
    boton.click()
    expect(page.get_by_text("Aviso de prueba")).to_be_visible()
    boton.click()
    expect(boton).to_have_text("Avisos")


def test_la_bandeja_llega_mas_alla_de_las_200_primeras(page: Page, api):
    """La API da 200 por página; la antigua quedaba fuera de la bandeja, la cola de revisión y el tablero."""
    todas = [ticket(n) for n in range(1250, 1000, -1)]

    def pagina(route) -> list:
        q = parse_qs(urlsplit(route.request.url).query)
        desde = int(q["offset"][0])
        return todas[desde : desde + int(q["limit"][0])]

    api(r"/api/requests\?", pagina)
    page.goto(BASE)
    expect(page.locator(".rows li")).to_have_count(250)
    expect(page.locator(".rows")).to_contain_text("Caso 1001")
