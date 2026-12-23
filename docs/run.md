# Локальный запуск MedRoute

## 1. Подготовка

Откройте корень репозитория. Основной способ запуска — Python 3.12 и Docker Compose. Для Windows доступен также запуск через установленные PostgreSQL 16/17 и Python 3.12 без Docker.

**Windows PowerShell**:

```powershell
py -3.12 scripts/init_env.py
docker compose up --build -d
```

**Linux / macOS**:

```bash
python3 scripts/init_env.py
docker compose up --build -d
```

Скрипт один раз генерирует случайные пароли и технические токены в локальном .env, сохраняя уже заданные значения. Обе МИС выполняют миграции и однократно создают синтетические записи. Сервисы слушают только loopback хоста; базы приложения не пробрасываются наружу.

```bash
docker compose ps
docker compose logs --tail 50 mis-a mis-b
```

Проверка доступности:
- http://127.0.0.1:8801/healthz — МИС A;
- http://127.0.0.1:8802/healthz — МИС B.


### Windows без Docker

Нужно установить Python 3.12 и PostgreSQL. Скрипт использует бинарные файлы установленного PostgreSQL, но создаёт два собственных кластера и не изменяет существующие службы и их базы. В обычном PowerShell, не от администратора, запустите команды по очереди:

```powershell
py -3.12 -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
.\.venv\Scripts\python.exe scripts/run_local_windows.py --pg-bin 'C:\Program Files\PostgreSQL\16\bin'
```

Путь к bin замените на фактический путь вашей установки. Данные находятся в `%LOCALAPPDATA%\MedRoute\db-A` и `db-B`; базы используют loopback-порты 55441/55442, МИС — 8801/8802. Скрипт создаёт .env при первом запуске, выполняет миграции и однократно заполняет пустые базы.

Оставьте окно открытым. Остановка — Ctrl+C. Данные сохраняются; следующий запуск использует те же кластеры. Не удаляйте .env и каталоги баз для обычного обновления. Перед обновлением исходников остановите стенд, выполните `git pull --ff-only` и повторите команду запуска. Журналы PostgreSQL — `postgres-A.log` и `postgres-B.log` в каталоге данных MedRoute.

## 2. Вход и сценарий

| Сторона | Адрес | Учётная запись | Пароль в локальном .env |
|---|---|---|---|
| МИС A | http://127.0.0.1:8801/ | a-doctor | DEMO_A_PASSWORD |
| МИС A | тот же | a-admin | DEMO_A_PASSWORD |
| МИС B | http://127.0.0.1:8802/ | b-receiver | DEMO_B_PASSWORD |
| МИС B | тот же | b-scheduler | DEMO_B_PASSWORD |
| МИС B | тот же | b-admin | DEMO_B_PASSWORD |
| МИС B | тот же | b-auditor | DEMO_B_PASSWORD |

На стенде A и C допущены к консультациям B; у D соглашения нет. Выделение слотов выполняется заранее, без посредника в процессе записи.

1. В МИС B под b-scheduler откройте слот для A или всех допущенных партнёров. Для сквозного прогона выберите время начала через несколько минут, чтобы можно было завершить приём в ходе того же сеанса.
2. В МИС A под a-doctor создайте направление, выберите МО B, период и свободный слот. Подтвердите запись.
3. В МИС B под b-receiver откройте приём. После наступления времени зафиксируйте состоявшийся приём, оформите заключение, затем сохраните исправленную версию с причиной.
4. Вернитесь в A и обновите направление. После фоновой доставки статус «Выполнено», обе версии заключения доступны. Смена/отзыв соглашения под b-admin не удаляет уже созданную запись.
5. Под a-admin откройте «Сопоставление услуг», загрузите справочник B и проверьте соответствие. Отключение связи блокирует новую запись, не меняет ранее подтверждённую.
6. Для другой записи попробуйте отмену только записи или всего направления до времени начала. Журнал действий доступен роли b-auditor.

## 3. Остановка, сохранение и восстановление Docker

```bash
docker compose down
docker compose up -d
```

Тома PostgreSQL сохраняются, миграции и заполнение стенда не дублируют данные. Для **сброса только локальных демонстрационных данных** используйте `docker compose down -v`, затем запустите Compose заново. Это удаляет обе базы данного стенда; не использовать для сохранения прогресса. Не удаляйте .env при сохранённых томах, иначе изменятся параметры доступа.

## 4. Тесты

Используйте только отдельные пустые тестовые базы, не базы запущенного приложения.

```bash
docker compose -f compose.test.yaml -p medroute-tests up -d --wait
```

**PowerShell**:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-browser.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe scripts/run_tests.py --browser
```

**Linux / macOS**:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/run_tests.py --browser
```

При отсутствии системных библиотек Chromium на Linux используйте штатную инструкцию Playwright (install --with-deps chromium). Без --browser выполняется backend-часть. Скрипт формирует DSN только для двух test-db на loopback и не выводит пароли. Тесты требуют чистые базы; перед повторным независимым прогоном удалите **только тестовый проект**, затем снова запустите его:

```bash
docker compose -f compose.test.yaml -p medroute-tests down -v
```

Результаты: [протокол локальной приёмки](tests/execution.md). Все медицинские записи в стенде — синтетические; реальные правила идентификации пациента и согласования клинической эквивалентности услуг остаются отдельными решениями.
