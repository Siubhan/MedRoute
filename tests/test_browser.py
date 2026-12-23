"""Полный пользовательский сценарий в браузере на двух реальных МИС."""
import os
from contextlib import ExitStack
from datetime import date,timedelta
from pathlib import Path
import time

import pytest
from medroute.auth import utcnow
from medroute.seed import seed_id
from tests.test_booking import new_slot
from tests.test_live_exchange import free_port,server

def no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth+1"),page.url

def login(page,base,user,password):
    page.goto(str(base))
    page.get_by_label("Логин",exact=True).fill(user)
    page.get_by_label("Пароль",exact=True).fill(password)
    page.get_by_role("button",name="Войти",exact=True).click()

def test_browser_full_workflow(demo_databases,demo_credentials):
    if os.getenv("MEDROUTE_BROWSER_TEST")!="1":
        pytest.skip("Set MEDROUTE_BROWSER_TEST=1 after installing requirements-browser and Chromium")
    from playwright.sync_api import sync_playwright
    tokens,password=demo_credentials
    pa,pb=free_port(),free_port()
    while pb==pa:pb=free_port()
    with ExitStack() as stack:
        b=stack.enter_context(server("B",demo_databases["B"][0].database_url,pb,pa,tokens))
        a=stack.enter_context(server("A",demo_databases["A"][0].database_url,pa,pb,tokens))
        starts=utcnow()+timedelta(seconds=24)
        slot=new_slot(demo_databases["B"][2],starts_at=starts,ends_at=starts+timedelta(minutes=30))
        with sync_playwright() as pw:
            options={"headless":True}
            exe=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
            if exe:options.update(executable_path=exe,args=["--no-sandbox","--single-process","--no-zygote","--disable-dev-shm-usage"])
            browser=pw.chromium.launch(**options)
            context=browser.new_context(viewport={"width":1280,"height":800})
            doctor=context.new_page();receiver=context.new_page()
            errors=[]
            for page in [doctor,receiver]:page.on("pageerror",lambda e:errors.append(str(e)))
            login(doctor,a.base_url,"a-doctor",password)
            doctor.get_by_role("heading",name="Направления",exact=True).wait_for()
            if not doctor.locator("details").first.evaluate("(e)=>e.open"):
                doctor.get_by_text("Новое направление",exact=True).click()
            doctor.get_by_label("Пациент",exact=True).select_option(str(seed_id("A","patient-A")))
            doctor.get_by_label("Услуга",exact=True).select_option(str(seed_id("A","service-A")))
            doctor.get_by_label("Обоснование",exact=True).fill("Синтетический браузерный сценарий")
            doctor.get_by_role("button",name="Создать направление",exact=True).click()
            doctor.get_by_text("Синтетический браузерный сценарий",exact=True).wait_for()
            # Сбой выдачи не уничтожает направление или параметры поиска.
            pattern="**/local/referrals/*/slots?*"
            def unavailable(route):
                route.fulfill(status=503,json={"detail":"МИС партнёра недоступна. Повторите поиск позже."})
            doctor.route(pattern,unavailable)
            doctor.get_by_role("button",name="Найти свободные слоты",exact=True).click()
            doctor.locator("#slot-results").get_by_role("alert").wait_for()
            doctor.unroute(pattern,unavailable)
            doctor.get_by_role("button",name="Повторить поиск",exact=True).click()
            target=doctor.locator(f'[data-slot-id="{slot}"]')
            target.wait_for()
            # Изменив период, врач не может отправить старый выбор.
            until=doctor.get_by_label("До (не включая)",exact=True)
            original_until=until.input_value()
            until.fill((date.fromisoformat(original_until)+timedelta(days=1)).isoformat())
            target.wait_for(state="detached")
            until.fill(original_until)
            doctor.get_by_role("button",name="Найти свободные слоты",exact=True).click()
            booking_replies=[]
            book_pattern="**/local/referrals/*/book"
            def lose_book_reply(route):
                result=route.fetch()
                booking_replies.append(result.status)
                route.abort()
            doctor.route(book_pattern,lose_book_reply)
            target.get_by_role("button",name="Записать",exact=True).click()
            doctor.locator("#ref-detail").get_by_text("Записан",exact=True).first.wait_for(timeout=15000)
            doctor.unroute(book_pattern,lose_book_reply)
            assert booking_replies==[200]
            ref=next(r for r in doctor.request.get(str(a.base_url).rstrip("/")+"/local/referrals").json()["items"]
                     if r["reason"]=="Синтетический браузерный сценарий")
            aid=ref["appointments"][0]["appointmentId"]
            doctor.get_by_role("button",name="Записи",exact=True).click()
            record=doctor.locator(f'[data-outgoing-appt-id="{aid}"]')
            record.get_by_text("Записан",exact=True).wait_for()
            doctor.set_viewport_size({"width":390,"height":844});no_overflow(doctor)
            doctor.set_viewport_size({"width":1280,"height":800})
            record.get_by_role("button",name="Открыть направление",exact=True).click()
            doctor.locator("#ref-detail").get_by_text("Запись подтверждена",exact=True).wait_for()
            doctor.locator("#ref-detail").get_by_text("Отменить запись",exact=True).first.wait_for()
            doctor.locator("#ref-detail").get_by_text("Отменить направление",exact=True).first.wait_for()
            no_overflow(doctor)
            if dest:=os.getenv("MEDROUTE_SCREENSHOTS"):
                Path(dest).mkdir(parents=True,exist_ok=True)
                doctor.screenshot(path=str(Path(dest)/"doctor-desktop.png"),full_page=True)
            login(receiver,b.base_url,"b-receiver",password)
            receiver.get_by_role("heading",name="Назначенные приёмы",exact=True).wait_for()
            receiver.locator(f'[data-appt-id="{aid}"]').click()
            receiver.get_by_text("Синтетический браузерный сценарий",exact=True).wait_for()
            no_overflow(receiver)
            # Начало приёма наступает по реальным часам, не подменяем серверную логику.
            time.sleep(max(0,(starts-utcnow()).total_seconds())+.2)
            receiver.get_by_role("button",name="Приём состоялся",exact=True).click()
            receiver.get_by_label("Текст",exact=True).fill("Синтетическое заключение 1")
            receiver.get_by_role("button",name="Сохранить заключение",exact=True).click()
            receiver.get_by_label("Причина исправления",exact=True).fill("Уточнение")
            receiver.get_by_label("Текст",exact=True).fill("Синтетическое заключение 2")
            receiver.get_by_role("button",name="Сохранить новую версию",exact=True).click()
            receiver.get_by_text("Версия 2",exact=False).first.wait_for()
            for _ in range(100):
                v=doctor.request.get(str(a.base_url).rstrip("/")+f"/local/referrals/{ref['id']}").json()
                if v["status"]=="CLOSED" and v["appointments"][0]["latestConclusionVersion"]==2:break
                time.sleep(.25)
            else:raise AssertionError(v)
            doctor.get_by_role("button",name="Обновить",exact=True).click()
            doctor.get_by_text("Синтетическое заключение 2",exact=True).wait_for()
            for page in (doctor,receiver):
                page.set_viewport_size({"width":390,"height":844});no_overflow(page)
            if dest:
                doctor.screenshot(path=str(Path(dest)/"doctor-mobile.png"),full_page=True)
                receiver.screenshot(path=str(Path(dest)/"receiver-mobile.png"),full_page=True)
            for role,title in [("b-scheduler","Расписание"),("b-admin","Договорённости"),("b-auditor","Аудит")]:
                receiver.get_by_role("button",name="Выйти",exact=True).click()
                login(receiver,b.base_url,role,password)
                receiver.get_by_role("heading",name=title,exact=True).wait_for()
                no_overflow(receiver)
            doctor.get_by_role("button",name="Выйти",exact=True).click()
            login(doctor,a.base_url,"a-admin",password)
            doctor.get_by_role("button",name="Сопоставление услуг",exact=True).click()
            doctor.get_by_role("heading",name="Сопоставление услуг",exact=True).wait_for()
            doctor.get_by_label("Услуга своей МО",exact=True).select_option(str(seed_id("A","service-A")))
            doctor.get_by_label("МО-партнёр",exact=True).select_option("MO-B")
            doctor.get_by_role("button",name="Загрузить справочник",exact=True).click()
            doctor.get_by_label("Услуга партнёра",exact=True).select_option(str(seed_id("B","service-B")))
            doctor.get_by_role("button",name="Сохранить соответствие",exact=True).click()
            doctor.get_by_text("Соответствие сохранено.",exact=True).wait_for()
            no_overflow(doctor)
            assert not errors,errors
            browser.close()
