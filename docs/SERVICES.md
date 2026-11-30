# Сервисы и задачи — описание

---

## Celery задачи (расписание)

| Задача | Расписание | Модуль | Описание |
|--------|-----------|--------|----------|
| `collect_all_active_lots` | каждые 20 сек, `expires=20` | `app.tasks.collectors` | Динамический batch: ceil(due/3), min=5, max=50. Проектная цель — полный цикл ≤60 сек, **фактически на проде ~110 сек** (см. «Пропускная способность» ниже) |
| `collect_all_history` | раз в час (мин. 0) | `app.tasks.collectors` | История для watchlist предметов. Обрабатывает уникальные пары параллельно (`HISTORY_CONCURRENCY=6` чанков, см. ниже) — фикс CPU-спайков на проде 2026-06-29. Окно :00–:11 зарезервировано под неё (сдвиг фаз с `calculate_market_stats_batch`); цепочка `calculate_all_market_stats.delay()` в конце удалена 2026-07-07 |
| `calculate_market_stats_batch` | каждые 5 мин (:12–:57) | `app.tasks.analyzers` | Порционный пересчёт market_statistics: 10 слотов в час, слот пары = `crc32(f"{item_id}\|{region}") % 10`; дифф-пропуск пар без новых продаж (один SQL-запрос: `sales_history.collected_at > market_statistics.calculated_at`, окно 26ч, индекс `ix_sales_collected_at`); пары без строки market_statistics считаются всегда; в 04:12–04:57 МСК — force-круг без диффа (полное обновление всех пар раз в сутки). Введена 2026-07-07 вместо ежечасного залпа 193–236с |
| `calculate_all_market_stats` | — (ручной инструмент, из расписания и цепочки убрана 2026-07-07) | `app.tasks.analyzers` | Полный пересчёт market_statistics всех активных пар (включая 24ч/48ч/7д/30д окна) — запуск вручную через `celery call`, например после миграций |
| `delete_old_data` | ежедневно 03:00 | `app.tasks.cleanup` | Данные старше 120 дней |
| `sweep_expired_tiers` | ежедневно 03:30 | `app.tasks.tiers` | Понижение до `base` пользователей с истёкшим `tier_expires_at` + деактивация лишних карточек watchlist сверх нового лимита |
| `collect_emission` | каждые 2 мин | `app.tasks.collectors` | Опрос `GET /RU/emission`, детект start/end выброса, Redis-дедупликация (`emission:current_fingerprint`), запись событий в `emission_events` (старт → `notified=False`; конец → `ended_at`; seed первого запуска → `notified=True, end_notified=True`). С 2026-07-08 worker сам НЕ рассылает Telegram — рассылку делает `telegram_bot::notify_emission_events` (см. раздел Telegram) |
| `audit_auction_status` | — (только вручную, beat НЕТ) | `app.tasks.audit` | Разовый бэкфилл `master_items.on_auction` — реальная торгуемость через Stalcraft API. Запуск через `POST /admin/audit-auction-status` (см. ниже) после обновления каталога |
| `collect_artifact_lots` | `crontab(minute="*")` + джиттер старта до 10 с | `app.tasks.feed_collector` | «Лента»: обход набора (`services/feed/scope.feed_scope_clause()` — единственный источник правила, 383 предмета: артефакты, снаряжение рангов veteran/master/legend, части, премиум, пропуска) с **полной** пагинацией `/lots` по `data["total"]`, скоринг по трём тирам продажи и перезапись `feed_lots` + апсерт наблюдений в `lot_observations` (все лоты среза, не только выгодные). Бюджет `FEED_BUDGET_UNITS_PER_MIN=200` ед/прогон, Redis-лок `feed:scan:lock` (NX EX 300) против наложения, резумируемый курсор, два темпа «горячие/холодные». Расписание по **стенным часам**, а не `timedelta(60)`: у `timedelta` фаза привязана к старту beat, и при рестарте контейнеров цикл ленты выпускался в ту же секунду, что watchlist-тик и `collect_emission` (реальные 429 при среднем расходе ~42 % лимита) |
| `collect_artifact_history` | раз в час (мин. 15) + джиттер до 30 с | `app.tasks.feed_collector` | История продаж по всем артефактам — опора расчёта прибыли ленты. Пишет `sales_history` с `user_id = NULL`. ~3.4 ед/мин в часовом среднем. Минута :15 выбрана вне окна `collect_all_history` (:00–:11); обход растянут паузой `HISTORY_ITEM_DELAY = 2.0` с между предметами примерно на 4 минуты (~52 ед/мин вместо 206 ед за одну минуту) |
| `resolve_lot_observations` | `crontab(minute="13,28,43,58")` | `app.tasks.feed_collector` | Закрывает наблюдения за исчезнувшими лотами: `sold` / `expired` / `withdrawn`. К внешнему API **не обращается** — читает только `lot_observations` и `sales_history`. Строка берётся не раньше чем через `LOT_OBS_RESOLVE_DELAY_HOURS = 2` после `last_seen_at`: история артефактов приезжает раз в час, на свежих строках сделки в `sales_history` ещё нет и резолвер пометил бы их `withdrawn`. Порция — `LOT_OBS_RESOLVE_BATCH = 5000`. Минуты выбраны вне окна `collect_all_history` (:00–:11) и вне слотов `calculate_market_stats_batch` / `calculate_artifact_variant_stats` / `collect_artifact_history` |
| `recalc_sale_survival` | `crontab(hour="4", minute="7")` | `app.tasks.analyzers` | Пересчитывает кривую дожития `sale_survival` из `lot_observations` (P1-4 фаза B, ТЗ `docs/tasks/sale-survival-curve.md`). К внешнему API **не обращается**. Раз в сутки: окно выборки `SURVIVAL_WINDOW_DAYS = 14`, и за час оно не меняется настолько, чтобы это было видно в стратах по 200+ наблюдений. Таблица перестраивается целиком (`DELETE` + `INSERT`) — страта, переставшая набирать `MIN_STRATUM_N`, обязана **исчезнуть**: устаревшая строка хуже отсутствующей, потребители умеют деградировать. Идемпотентна, `max_retries=0`. Только `source = 'live'` |
| `calculate_artifact_variant_stats` | :14, :24, :34, :44, :54 | `app.tasks.feed_collector` (сервис — `app.services.analytics.variant_stats`) | Пересчёт `artifact_variant_stats` (вариант = предмет × qlt × ptn) по продажам за 30 д. Шаг 10 мин вне окна `collect_all_history` и вне слотов `calculate_market_stats_batch` — чтобы не воспроизвести CPU-плато (`docs/tasks/cpu-spikes-recurring-2026-07-06.md`) |

### Логика дедупликации watchlist

```python
# Вместо: for entry in all_watchlist_entries → api_call(entry.user_id, entry.item_id)
# Делаем: уникальные пары → 1 вызов на пару

unique_pairs = {(e.item_id, e.region) for e in all_active_watchlist}
for item_id, region in unique_pairs:
    data = api.get_lots(item_id, region)
    save_to_collected_data(user_id=None, item_id=item_id, region=region, data=data)
    cache.set_lots(region, item_id, data)  # Redis кэш
```

Результат: 100 пользователей следят за одним товаром → **1 API запрос**.

### Логика collect_all_active_lots (динамический batch)

Задача запускается каждые 20 секунд, обрабатывает только предметы, которым пора обновиться.
Размер батча вычисляется динамически — чтобы полный цикл обновления всех предметов укладывался в ~60 сек при любом объёме watchlist:

```python
LOTS_REFRESH_INTERVAL = 20    # секунд между запусками задачи
LOTS_REQUEST_DELAY    = 0.2   # секунд между API-запросами внутри запуска
TARGET_CYCLE_SEC      = 60    # целевой полный цикл (1 мин)
MAX_LOTS_PER_RUN      = 50    # потолок: 50 × 0.2с = 10с < 20с расписания
MIN_LOTS_PER_RUN      = 5     # минимум

refresh_threshold = now - timedelta(seconds=LOTS_REFRESH_INTERVAL)

# Берём только «просроченные» пары (order by last_successful_check ASC NULLS FIRST)
due_pairs = {
    (e.item_id, e.region): e
    for e in watchlist
    if e.last_successful_check is None or e.last_successful_check < refresh_threshold
}

# Динамический batch: сколько нужно взять чтобы покрыть всё за TARGET_CYCLE_SEC
runs_per_cycle = TARGET_CYCLE_SEC / LOTS_REFRESH_INTERVAL   # = 3 запуска за 1 мин
dynamic_batch  = max(MIN_LOTS_PER_RUN, min(ceil(len(due_pairs) / runs_per_cycle), MAX_LOTS_PER_RUN))
pairs_to_collect = dict(list(due_pairs.items())[:dynamic_batch])
```

| Уникальных предметов | batch | Цикл | Запросов/мин | % лимита |
|---|---|---|---|---|
| 15 | 5 | ~60с (~1 мин) | ~30 | 7.5% |
| 50 | 17 | ~60с (~1 мин) | ~100 | 25% |
| 100 | 34 | ~60с (~1 мин) | ~200 | 50% |
| 200 | 50 (max) | ~80с | ~300 | 75% |
| 800 | 50 (max) | ~320с | ~300 | 75% |

Лимит архитектуры: при насыщении `MAX_LOTS_PER_RUN=50` сбор лотов стабилизируется на ~150 запросов/мин (~300 токенов, 75% от 400), независимо от размера watchlist — запас остаётся для `/history` и калибровочных задач.

### Пропускная способность: фактический цикл ~110 с (замер прода 2026-08-07)

Таблица выше описывает проектную цель, а не факт. Реальные числа при 285 уникальных парах watchlist и включённой «Ленте артефактов»:

| Величина | Проект | Факт |
|---|---|---|
| Полный цикл обновления предмета | ≤60 с | **~99–122 с** |
| Длительность одного прогона | ≤10 с (50 × 0.2 с) | **22–38 с** |
| Расход API (оценка по логам) | — | **~340 из 400 ед/мин** (watchlist ~140 + лента 200) |

**Цикл 60 с недостижим при включённой ленте, и это ограничение внешнего API, а не сервера.** 285 пар × 2 ед за круг в 60 с = 570 ед/мин — вдвое выше лимита 400. Наблюдаемые ~110 с — равновесие, в котором обе подсистемы укладываются в лимит. Значение принято как норма (решение пользователя 2026-08-07); ускорение возможно только в обмен на бюджет ленты (`FEED_BUDGET_UNITS_PER_MIN`), а не «оптимизацией кода».

Оценка расхода снята по логам, а не по счётчику лимитера — подтвердить через `GET /admin/stats` при следующем заходе на прод.

### Срок годности периодических тиков (`expires`)

Прогон `collect_all_active_lots` (22–38 с) длиннее собственного такта (20 с), цикл ленты (58–73 с) — длиннее своего (60 с). Без `expires` неуспевшие тики копились в очереди `collector` бесконечно: замер 2026-08-06 показал **2330 задач и рост**, лаг в часы, обновление предмета раз в ~140 с и 11 подряд отменённых циклов ленты (`units=0` — задачи выполнялись не в ту минуту, на которую планировались, и попадали в окно `collect_all_history`).

С 2026-08-07 (`a6829d6`) у трёх частых задач задан срок годности: `collect_all_active_lots` — 20 с, `collect_artifact_lots` — 55 с, `collect_emission` — 110 с. Просроченный тик отбрасывается брокером: следующий соберёт те же предметы по `last_successful_check`, поэтому потери данных нет. Там же `worker_concurrency` поднят 2 → 3 (сервер четырёхъядерный; четвёртое ядро оставлено postgres и backend) — до этого потолок задавали слоты Celery, и добавление ядер на сервер эффекта не давало.

Разовая расчистка накопленного backlog: `docker compose -f docker-compose.prod.yml exec -T worker celery -A app.tasks.celery_app purge -f -Q collector`.

---

## app/services/collector/client.py — StalcraftClient

HTTP клиент для Stalcraft API. Все запросы проходят через rate limiter.

**Методы:**
- `get_auction_lots(item_id, offset, limit)` — активные лоты предмета
- `get_auction_history(item_id, offset, limit)` — история продаж
- `get_emission()` — статус радиационного выброса

При ответе `401` автоматически обновляет OAuth токен и повторяет запрос.  
При ответе `429` — немедленный `raise RuntimeError` без блокировки worker-слота
(с 2026-07-06; ранее был блокирующий `sleep(60)`, растягивавший весь батч).
Retry происходит естественно через механизм `due_pairs`: упавший item не
получает `last_successful_check` и попадает в следующий 20-секундный тик
коллектора. Исключение: `backend/app/scripts/backfill_sales_qlt.py` держит
свою явную паузу 60с перед ретраем страницы внутри самого скрипта.

---

## app/services/auth/token_manager.py — TokenManager

OAuth2 Client Credentials flow для Stalcraft API.

**Поток:**
1. POST `https://exbo.net/oauth/token` → получаем `access_token`
2. Токен кешируется в Redis (`stalcraft:access_token`, TTL = expires_in - 60s)
3. При каждом запросе к API берём токен из кэша

**Методы:**
- `get_token()` — возвращает валидный токен (из Redis или запрашивает новый)
- `invalidate()` — сбрасывает кэш (вызывается при 401)

---

## app/services/catalog/github_parser.py — sync_catalog

Синхронизирует каталог предметов с GitHub репозиторием EXBO-Studio/stalzone-database.

**Источник:** `https://raw.githubusercontent.com/EXBO-Studio/stalzone-database/main/ru/listing.json`

**Логика:**
- Скачивает listing.json (**2329** предметов, замер 2026-08-20; из них 2250 видимых в `/items`)
- Парсит item_id из пути (`/items/artefact/biochemical/04yr.json` → `04yr`)
- Определяет category из пути (`artefact/biochemical`)
- `can_be_batch_traded = False` для weapon, armor, attachment, weapon_modules, backpacks
- Делает UPSERT по `item_id` (обновляет если уже есть)

---

## app/services/analytics/pricing.py — общие хелперы расчёта цены

Чистые функции без обращения к БД, используются `profitable_lots.py`,
`market_stats.py` и `monitoring.py` — единая логика sell_options/риска/профита.

**Константы:**
- `COMMISSION = 0.05` — комиссия аукциона
- `GLITCH_RATIO = 0.05` — глитч-цена, отбрасывается в `compute_reference`
- `REF_HALF_LIFE_HOURS = 48.0` — период полураспада веса сделки в `weighted_reference`
- `MIN_REF_SAMPLES = 3` — минимум сделок за 24ч для **метки тренда**; за уверенность
  опоры больше **не** отвечает (с 2026-08-16 её задаёт эффективный вес)
- `MIN_REF_WEIGHT = 5.0` — пол по данным: эффективный вес ниже → `below_floor=True`
  и `confidence="low"`; торгового сигнала нет (лента и watchlist)
- `REF_CONF_HIGH_WEIGHT = 10.0` — эффективный вес для `confidence="high"`;
  между `MIN_REF_WEIGHT` и этим порогом — `"medium"`
- `TRIM_RATIO = 3.0` — цена вне `[med / 3, med × 3]` (med — **взвешенная** медиана)
  считается выбросом и в опору не входит
- `FAST_RATIO = 0.94` / `NORMAL_RATIO = 1.00` / `PREMIUM_RATIO = 1.06` — ценовые тиры,
  множители к `ref`. Откалиброваны по факту исполнения (с 2026-08-16, было `0.97/1.00/1.05`):
  квантили цен реальных сделок варианта в сутки после среза, медиана **по вариантам**
  (не по сделкам — оборот перевешивают несколько ликвидных вариантов), 6 срезов за 3 недели
  → `q25 = 0.937`, `q50 = 0.997`, `q75 = 1.058`. Разбор — `docs/tasks/quantile-sell-tiers.md`
- `FILL_PROBABILITY = {fast: 75, normal: 50, premium: 25}` — доля сделок варианта,
  проходящих по цене тира или выше (в процентах); уходит в `sell_options` как есть
- `TREND_SOFT_RATIO = 0.95` — `median_24h / median_7d` ниже → `trend="falling"`
- `TREND_DROP_RATIO = 0.75` — тот же порог по медиане **асков**, фоллбек-метка тренда
- `STALE_SECONDS = 90` — снэпшот старше → сигналу не доверяем
- `HIGH_VOLATILITY = 30.0`, `MED_VOLATILITY = 15.0` — пороги `classify_risk`
- `RISK_MARGIN_MULT = {low: 1.0, medium: 1.3, high: 1.6}` — множитель требуемой маржи
- `MIN_BATCH_SAMPLES = 3`, `BATCH_BUCKETS` — пороги/бакеты для поправки на размер пачки

**Функции:**
- `classify_risk(volatility_pct)` → `low`/`medium`/`high` по волатильности 7д
- `weighted_median(pairs)` / `weighted_reference(samples, now, half_life_hours)` —
  медиана продаж за 7д, взвешенная по возрасту сделки (`вес = 0.5 ** (age_h / 48)`).
  Плоская медиана 7д на трендовом рынке отражает цену ~3.5-дневной давности и на
  падающем рынке обещает прибыль, которой уже нет. Перед расчётом отбрасываются выбросы
  (`_trim_outliers`: цены вне `[med / TRIM_RATIO, med × TRIM_RATIO]` вокруг взвешенной
  медианы), поэтому `samples`/`weight` описывают то, на чём опора реально построена.
  Возвращает `{ref, samples, weight, confidence}`, где `weight = Σ 0.5 ** (age_h / 48)` —
  **эффективное** число сделок (три сделки трёхдневной давности ≈ 1, а не 3).
  Отсечка по кратности, а не по MAD: MAD зависит от плотности цен и на круглых
  ценах схлопывается (живой `wgwz` — полоса 0.4 % от цены, срезалось 19 сделок из 39).
- `compute_reference(*, weighted_hist, median_hist, sample_count, median_24h, sample_count_24h, median_now, current_min, weight)`
  — **единая** опорная цена `ref` для карточки, сигналов, часовой статистики и Радара
  (keyword-only: сигнатура менялась, позиционные вызовы должны падать явно).
  Приоритет: `weighted_hist` → `median_hist` (плоская медиана 7д) → `current_min`
  (только если истории нет вовсе — иначе профит математически невозможен).
  `trend` — **метка, не корректирует ref**: по `median_24h / median_hist` с порогом
  `TREND_SOFT_RATIO` и **только при `sample_count_24h >= MIN_REF_SAMPLES`** (одна-две
  сделки за сутки — выброс, а не уровень рынка: метка получалась противоположной
  реальности, а на графике инвертировалась покраска точек). Иначе фоллбек по
  `median_now` (медиана асков) с порогом `TREND_DROP_RATIO`, без публикации процента.
  Глитч-цены отбрасываются здесь же.
  Возвращает `{ref, source: "weighted_history"|"history"|"current_fallback", trend,
  trend_pct, weight, confidence, below_floor, samples, samples_24h, median_7d}`.
  Если результат не `None` — `ref` всегда `int > 0`.
  `confidence` — три уровня по **эффективному весу** (`weight`), а не по сырому count:
  `high` ≥ `REF_CONF_HIGH_WEIGHT`, `medium` ≥ `MIN_REF_WEIGHT`, иначе `low`.
  `below_floor = weight < MIN_REF_WEIGHT` — **признак, а не поведение**: число
  возвращается всегда, решение «не давать сигнал» принимает вызывающий. Гейт применяют
  лента (`variant_stats.compute_variant`) и watchlist (`profitable_lots`); карточка
  предмета и Радар — **нет** (показывают оценку с пометкой уверенности). У источников
  `history` / `current_fallback` эффективного веса нет по определению, поэтому они
  всегда ниже пола — сигналов там, где истории продаж нет вовсе, больше не будет.
  Усадки к родительскому уровню (`shrunk_history`) здесь **нет и не должно быть**:
  `qlt`/`ptn` — главный ценообразующий признак, соседнее качество это другой товар
  (у Магмы 145 тыс. против 9.5 млн). Замер: усадка спасала 3665 вариантов из 3665,
  66.3 % полученных опор лежали вне всего диапазона реальных сделок за 30 дней.
- `matching_lot_prices(raw_lots, master, quality_filter, enchant_filter, now)` — цены
  за штуку ликвидных лотов снэпшота под фильтром качества/заточки; общая основа для
  «текущего минимума» (`monitoring.py`) и «медианы текущих цен» (`profitable_lots._filtered_median_now`).
- `tier_prices(ref)` → `{fast, normal, premium}` — **единственное место применения**
  множителей. Заведена, чтобы `market_stats._calculate_sell_options` (ветка
  `confidence="high"` со своим прогнозом времени) не держал вторую копию констант:
  копии обязаны совпадать, а независимые расходились. Копии в `market_stats.py` больше
  нет — модуль импортирует `tier_prices` и `FILL_PROBABILITY` из `pricing`
- `make_sell_options(ref, volume_7d, time_price_pairs=None)` — 3 ценовые точки
  fast/normal/premium (через `tier_prices`) с прогнозом времени (см. ниже,
  логика идентична `market_stats._calculate_sell_options`) и полем
  `fill_probability` (75/50/25) в каждом элементе
- `batch_bucket_for_amount(amount)` — бакет размера пачки (`x1`, `x2_5`, ... `x51_plus`)
- `expected_value(scenarios)` → `int | None` (с 2026-08-22) — ожидаемая прибыль лота:
  **максимум** `int(p / 100 × value)` по сценариям `{тир: (прибыль всего лота, p_sold_6h)}`.
  Максимум, а не среднее: игрок выбирает лучшую стратегию для каждого лота отдельно.
  Сценарий без измеренной вероятности (или с `value ≤ 0`) в максимум не входит; если её нет
  ни у одного — `None`, и потребитель ставит такую строку в конец. Подставлять `p = 1`
  запрещено. **Одна на трёх потребителей** — лента (`feed_collector`), сигналы
  (`profitable_lots`), Радар (`market_radar`); копия из `feed_collector` удалена, вторая
  копия неизбежно разошлась бы с первой
- `_build_sales_filter(quality_filter, enchant_filter)` — строит доп. условия фильтрации `SalesHistory` по `qlt`/`ptn` из `additional_info` (перенесена сюда 2026-06-28 из `app/api/v1/endpoints/monitoring.py`, чтобы сервисный слой `market_radar.py` не импортировал из слоя api/endpoints); используется в `monitoring.py` (history-эндпоинты) и в `market_radar.py` (медиана 7д для бакетов с заданным quality/enchant).
- `evaluate_lot_profit(buyout_per_unit, amount, sell_options, risk, min_margin_pct, batch_stats, tiers=("fast",))`:
  перебирает переданные тиры в порядке `tiers` и возвращает **первый**, на котором лот
  выгоден (`tier_used`). Умолчание — «только `fast`». Боевые вызовы **расходятся намеренно**:
  лента (`feed_collector`) и Радар (`market_radar._count_profitable_offers`) передают
  `TIER_ORDER`, сигналы «Избранного» (`profitable_lots`) — `SIGNAL_TIERS = ("fast",)`
  (с 2026-08-24); при ≥`MIN_BATCH_SAMPLES` реальных продажах
  в том же бакете цена продажи корректируется пропорционально медианной цене пачки —
  `batch_stats` **варианта** `(qlt, ptn)` у всех потребителей (лента —
  `artifact_variant_stats`, сигналы — `compute_variant_ref` с 2026-08-22, Радар —
  не передаёт вовсе); требуемая маржа = `min_margin_pct × RISK_MARGIN_MULT[risk]`.
  Возвращает `None` если невыгодно, иначе `{profit, profit_pct, profit_per_hour, tier_used,
  sell_price_used, breakeven_per_unit, ref_used}`. `breakeven_per_unit = buyout / (1 − COMMISSION)`
  — цена продажи с нулевой прибылью; считается **только здесь** и растекается через
  `signals` → Redis → API → UI (на фронте не пересчитывается).
- `format_hours(hours)` — человекочитаемое форматирование времени (`~3 ч`, `~2 дня`, ...)

---

## app/services/analytics/market_stats.py — calculate_market_stats

Пересчитывает `market_statistics` для одного предмета одного пользователя.

**Входные данные:**
- `sales_history` за последние 30 дней
- `collected_data` снэпшоты

**Что рассчитывается:**
- Ценовая статистика за 24ч, 48ч (Phase 0, под тарифы `advanced`+) и 7 дней
- Волатильность цены (stdev / mean * 100)
- Лучший час и день продажи (по объёму сделок)
- Бонус выходного дня (средняя цена сб+вс vs будни)
- Среднее время продажи из выкупов (`avg_sell_time_hours`)
- `sell_options` — 3 ценовых варианта с прогнозом времени
- `demand_signals` — информационный bulk_spike сигнал (`_recent_bulk_signal`): доля
  объёма продаж в пачках ≥10 шт за последние 24ч vs базовая доля за ~29 дней;
  `bulk_spike=true` при резком росте (>= `BULK_SPIKE_MIN_SHARE` и в
  `BULK_SPIKE_MULTIPLIER` раз больше базовой доли). `None`, если в одном из окон
  меньше `MIN_SALES_FOR_STATS` продаж. Не блокирует и не усиливает сигнал —
  только отображается в `/monitoring/item/{id}`.

**Алгоритм sell_options** (`pricing.make_sell_options`):

Три ценовые точки (все относительно `ref`, множители — `pricing.tier_prices`):
- **Быстро** (`fast`): `ref × 0.94`, `fill_probability = 75` — ниже рынка
- **Нормально** (`normal`): `ref × 1.00`, `fill_probability = 50` — по рынку
- **Выгодно** (`premium`): `ref × 1.06`, `fill_probability = 25` — выше рынка

`fill_probability` — доля сделок варианта, проходящих по цене тира или выше (замер и
оговорки — `docs/BUSINESS_LOGIC.md` §4). Ветка этого модуля свои множители больше не
держит: `tier_prices` + `FILL_PROBABILITY` импортируются из `pricing`.

⚠ **Имя поля историческое: это не вероятность продажи лота** (поправка 2026-08-16) — величина
посчитана по ценам **состоявшихся** сделок и о непроданных лотах не знает ничего. Подпись в
UI — «сделок дороже». Поле сохранено: как позиция цены в потоке сделок оно верно и полезно.

**Настоящая вероятность продажи — `p_sold_6h` / `p_sold_24h` (кривая дожития, фаза B,
выкачено 2026-08-17).** Каждый тир попадает в свою страту по отношению к опоре, и оттуда
читаются медиана срока среди проданных и `P(продан ≤ H)` по таблице `sale_survival`.
Прежние двенадцать чисел прогноза времени (множители `0.4 / 1.0 / 2.5` и лестница
`2/8/24 … 72/168/336` часов) не измерялись никогда и остались только фоллбеком:
`time_source = "heuristic"` в выдаче помечает именно их.

⚠ **Замеренный fill rate тиров не соответствует подписи 75 / 50 / 25.** Реальные
`P(продан ≤ 6 ч)` — **72 / 71 / 56 %** (`docs/tasks/sale-survival-curve.md` §2.4).

**Плоский участок есть, но лежит не там, где казалось.** «Быстро» и «Нормально»
различаются на **1.1 п.п.** вероятности при разнице цены 6 % — тир «Быстро» почти ничего
не покупает. «Выгодно» же стоит **15.7 п.п.** за те же +6 % цены, то есть это настоящий
размен. Дальше кривая падает круто: `ref × 1.10` → 44 %, `ref × 1.30` → 23 %.
Множители не меняются: они откалиброваны по ценам состоявшихся сделок и в этом качестве
корректны.

> Первая редакция (2026-08-17, до правки знаменателя) называла 84 / 85 / 79 % и вывод
> «верхний тир почти всегда предпочтителен». Вывод **отозван**: он был артефактом
> смещённой оценки, которая била по медленным стратам втрое сильнее и искажала форму
> кривой (§7.5 ТЗ).

**В ленте берётся другая стратификация** — по нормированной позиции плановой цены продажи
в стакане варианта. По силе признаки сопоставимы (ранговая корреляция с «продан ≤ 6 ч»
**−0.470** против **−0.444**, взаимная 0.582); лента считает по позиции не потому, что
признак сильнее, а потому, что **стакан у сборщика в руках и позиция есть даже у
вариантов без опоры** (ниже пола P0-2), тогда как в `sell_options` стакана нет.
Сырая глубина стакана (`cheaper_units`) непригодна: она немонотонна, потому что смешана
с ликвидностью варианта — «100+ единиц дешевле» даёт лучшую долю продаж просто потому,
что такие книги бывают только у оборотистых вариантов.

`net_price_per_unit = price × 0.95` — цена после комиссии аукциона 5% (показывается рядом с ценой выставления).

**Лучший час/день продажи** (best_sell_hour / best_sell_day):  
Взвешенный скор: 60% цена + 40% объём продаж по часам/дням.  
`sell_hours_by_day` — лучший час продажи для каждого дня недели (`{"Monday": 20, ...}`).

**Лучший час/день покупки** (best_buy_hour / best_buy_day):  
Час с минимальной средней ликвидной ценой по снэпшотам `collected_data`.  
`buy_hours_by_day` — лучший час покупки для каждого дня недели.

**Переиспользование под фильтром qlt/ptn** (← 2026-07-24, коммит `0367a96`):  
Блок «лучшее время продажи» вынесен в чистый хелпер `derive_sell_timing(sales)`
(`weighted_score` + `WEIGHT_PRICE`/`WEIGHT_VOLUME` подняты на уровень модуля), buy-side-прокси —
`derive_buy_timing(sales)` (час/день с минимальной средней ценой отфильтрованных продаж, вариант
B1). Ветка «с фильтром качества/заточки» эндпоинта `GET /monitoring/item/{id}` вызывает эти
хелперы + `_calculate_batch_stats`/`_avg_sell_time_from_buyouts` на отфильтрованном
`sales_history` за 30д (один фетч строк вместо двух scalar-запросов), чтобы `best_sell_*`,
`sell_hours_by_day`, `weekend_bonus`, `avg_sell_time_hours`, `batch_stats` и `best_buy_*`
соответствовали выбранной вариации. `calculate_market_stats` (агрегатная ветка) по поведению
не изменилась.

**Прогноз времени (coverage-based):**
- `coverage = matched_count / total_sales_30d × 100%`
- **high** (≥30% AND ≥10 точек) → интерполяция по реальным данным
- **medium** (10–30% AND ≥3 точки) → среднее × множитель по тиру
- **low** (<10%) → эвристика по продажам/день:
  - >8/д: fast=2ч, normal=8ч, premium=24ч
  - >2/д: fast=8ч, normal=24ч, premium=72ч
  - >0.3/д: fast=24ч, normal=72ч, premium=168ч
  - ≤0.3/д: fast=72ч, normal=168ч, premium=336ч

`confidence`: `low` / `medium` / `high` — по coverage, не по числу выкупов.

---

## app/tasks/collectors.py — логика сбора

### `_collect_lots_for_item(db, entry)`

1. Запрашивает активные лоты через API
2. Разделяет на **ликвидные** (endTime > now + 2ч) и **истекающие** (< 2ч)
3. Рассчитывает цены только по ликвидным лотам (`best_liquid_price_per_unit`)
4. Сохраняет снэпшот в `collected_data` с `user_id=None` (глобальный)
5. Вызывает `_publish_signals` — записывает предвычисленные выгодные лоты в Redis

### `collect_all_history` — параллельная обработка (фикс CPU-спайков 2026-06-29)

Раньше обрабатывала все уникальные пары `(item_id, region)` watchlist строго
последовательно (один `await` за раз) — прогон занимал 50+ секунд и
пересекался по времени с `collect_all_active_lots` (каждые 20с) на втором
forked worker-процессе, нагружая оба vCPU прода одновременно раз в час.

Теперь `unique_entries` делится round-robin на `HISTORY_CONCURRENCY = 6`
чанков (`unique_entries[i::HISTORY_CONCURRENCY]`), чанки обрабатываются
параллельно через `asyncio.gather`, каждый — в своей корутине со своей
`get_celery_db_session()` на весь чанк (одна `AsyncSession` нельзя
использовать параллельно из нескольких корутин). Внутри чанка items
обрабатываются последовательно с тем же per-item `try/except` +
`logger.error`. Количество запросов к Stalcraft API не изменилось
(`rate_limiter.py` централизован, не зависит от конкурентности вызовов) —
изменилось только время выполнения (секунды вместо 50+).
`force_refresh_all_history` и `_collect_history_for_item` не затронуты.

### `_publish_signals(db, item_id, region, snap)`

После каждого успешного сбора пишет в Redis ключ `signals:{user_id}:{item_id}:{region}:{qf}:{ef}` (TTL 300 сек) для каждой watchlist-записи с этим предметом, передавая личные `min_profit_margin_percent`/`exclude_less_than_amount` из `user_settings`.

Логика из `app/services/profitable_lots.py` (`compute_signals_for_entry`):
- Если снэпшот старше `STALE_SECONDS=90` сек — возвращает `None` (сигнал не публикуется)
- `ref`/`trend` — через `pricing.compute_reference` (приоритет `median_price_7d`, trend-guard по медиане текущего снэпшота, для фильтрованных записей — медиана по тем же qlt/ptn из `raw_lots`)
- Отфильтровывает истекающие лоты (< 2ч), лоты с `amount < exclude_less_than_amount` и невыгодные (`pricing.evaluate_lot_profit` возвращает `None`)
- **Допуск только по `fast` (с 2026-08-24):** `evaluate_lot_profit(..., tiers=SIGNAL_TIERS)`, `SIGNAL_TIERS = ("fast",)` — лот, выгодный лишь при выставлении по `normal`/`premium`, в сигнал **не попадает вовсе** (ни в Redis-ключ, ни в карточку, ни в уведомление), `tier_used` у всех лотов сигнала = `fast`. Ревизия 2026-08-22 переводила сигналы на `TIER_ORDER`, как в ленте, — сужено обратно как адресный поток, который приходит без спроса. **Лента и Радар не затронуты**, они по-прежнему передают `TIER_ORDER`. Персональный порог `min_profit_margin_percent` проверяется внутри тира и не ослаблен
- **Опора по варианту (с 2026-08-22):** для каждого лота берётся опора его `(qlt, ptn)` — `compute_variant_ref()`, ленивая карта `variants` (считается только для вариантов, у которых есть живые лоты). Варианты группируются из **той же** выборки `sales_30d`, которую функция уже загружает одним SELECT, тем же предикатом `_build_sales_filter`; ключ варианта с обеих сторон считает один резолвер `pricing.resolve_variant_key`. **Дополнительных SQL-запросов и запросов к Stalcraft API — ноль.** Ветка с фильтрами `quality_filter`/`enchant_filter` стала частным случаем: в карте один вариант. Если у варианта своей опоры нет (сделок не было либо опора ниже пола) — используется предметная запись `item_scope_entry` с `ref_scope: "item"`, сигнал **не теряется**
- **Статистика пачек тоже вариантная (с 2026-08-22, `321745d`):** `compute_variant_ref` кладёт в запись `batch_stats = _calculate_batch_stats(sales_variant)`, и `evaluate_lot_profit` получает `variant.get("batch_stats")`, а не `MarketStatistics.batch_stats`. Поправка на пачку — отношение `медиана_пачки / normal_price`; предметный числитель при вариантном знаменателе — отношение величин из разных выборок. Этим закрыто последнее известное расхождение с лентой (`docs/BUSINESS_LOGIC.md` §18)
- **Карта `variants` обрезается перед возвратом** (`321745d`): она считается лениво по **каждому просмотренному** лоту, а в сигнал попадают только выгодные — без обрезки в payload уезжают записи, на которые никто не ссылается (у «Ветки Калины» 29 записей на 9 лотов, **44 КБ** на ключ Redis). Остаются только `variant_key` из `lots` (прод: 497 → 59 записей, битых ссылок 0)
- ⚠ **Выборка `sales_30d` и её потребители связаны неявно.** `select()` тянет `sale_time`, `price_per_unit`, `amount`, `total_price`, `additional_info`: `amount` читает `_calculate_batch_stats`, `total_price` — `extract_time_price_pairs`. Обе функции берут поля у `Row` **по атрибуту**, поэтому недостающая колонка — это `AttributeError` на каждой watchlist-записи, а не деградация. Так и случилось 2026-08-22 (`50ea7dc`, инцидент ~12 минут). Добавляешь потребителя к этой выборке — проверь список колонок
- Профитные лоты сортируются по `ev_profit` убыв. (`None` — в конец, внутри хвоста прежний порядок по `profit_per_hour`). `ev_profit` = `pricing.expected_value(scenarios)` — общая функция ленты, сигналов и Радара
- Возвращает: `{lots, sell_options, variants, volume_7d, volatility_7d, ref, ref_source, trend, risk, total_profitable_amount, saturation_ratio, computed_at}`
  - `lots[i]` дополнительно содержит `profit`, `profit_pct`, `profit_per_hour`, `tier_used`, `sell_price_used`, `breakeven_per_unit`, `ev_profit`, `p_sold_6h` (вероятность тира, которым лот прошёл — без неё `ev_profit` в UI нечем объяснить), `variant_key` (`"{qlt}:{ptn}"`), `ref_scope` (`"variant"` | `"item"` — уровень опоры, которой посчитан лот; дублируется из `variants[k]` в саму строку, потому что по нему решается, будить ли пользователя, с 2026-08-22)
  - `variants[k]` — `{ref, ref_source, ref_confidence, ref_samples, ref_scope, trend, trend_pct, volume_7d, volatility_7d, risk, sell_options, batch_stats}` варианта. Верхнеуровневые `ref`/`sell_options`/`risk` **остались** (предметный уровень) — их читают графики и «Динамика цен»
  - **Гейт уведомления двухусловный** (`notifiable_lots()`): `tier_used ∈ NOTIFY_TIERS = ("fast",)` **И** `ref_scope ∈ NOTIFY_REF_SCOPES = ("variant",)`; в payload `profitable_lot` уходит `{**signal, "lots": notify}` (`tasks/collectors.py`). По тиру гейт после сужения допуска ничего дополнительно не режет и оставлен **страховкой** (возврат многотирового допуска не должен молча расширить поток). Реально фильтрует **опора**: лот на фоллбечной предметной опоре виден в карточке с пометкой «опора по предмету», но телефон не будит — предметная опора смешивает разнородный товар и завышает прибыль (замер: «Ветка Калины», 14 вариантов из 29 без своей статистики, все на опоре 650 000, верхний лот обещал +314.6 % при ценах измеренных соседей 160–564 тыс.). Старые payload'ы без поля уведомляют по-прежнему — `l.get("ref_scope", "variant")`. Прод после выкатки: `ref_scope` 214 `variant` / 28 `item` (11.6 %), уведомляемых 132 из 242
  - `saturation_ratio = total_profitable_amount / (sales_volume_7d / 7)` — индикатор перенасыщения рынка профитными лотами (`None`, если `sales_volume_7d` отсутствует/0)

Один и тот же ключ `signals:*` читают: `GET /monitoring/signals/{item_id}` и фронтенд (`GlobalFeed`/`feedStore` и `LotStatCard`, поллинг 30 сек) — единая точка истины, рассинхрон между лентой и карточкой невозможен (2026-06-15). До 2026-07-21 из `signals:*` уведомления читал и Telegram-бот (polling); теперь он консьюмер RabbitMQ (событие `profitable_lot` несёт тот же `signal`) — см. раздел «Telegram».

**Публикация `buymin:*` для Buy Sniper (2026-07-19):** дополнительно, для каждой
активной watchlist-записи `_publish_signals` вычисляет `cheapest_matching_lot`
(`app/services/profitable_lots.py` — проходит `snap.raw_lots`, фильтрует по
`_is_liquid` и `quality_filter`/`enchant_filter`, возвращает лот с минимальной `buyout // amount`)
и пишет Redis-ключ `buymin:{user_id}:{item_id}:{region}:{qlt}:{ench}` (JSON лота,
TTL `SIGNALS_TTL=300`с). В отличие от `signals:*` публикуется **всегда** — даже
когда лот не прибыльный для перепродажи (buy-alert срабатывает на любой лот
≤ порога, независимо от `evaluate_lot_profit`). Ключ читает эндпоинт
`GET /buy-sniper/` (обогащение `current_min`). До 2026-07-21 его читал и бот
(polling `notify_buy_alerts`); теперь бот получает `cheapest` прямо из события
`buy_alert` в RabbitMQ — из `buymin:*` уже не читает.

**Публикация push-событий в RabbitMQ (2026-07-20):** параллельно записи в Redis
`_publish_signals` публикует события в exchange `push.events` через
`app/services/push_broker.py`: `profitable_lot` (когда есть выгодные лоты, несёт
весь signal) и `buy_alert` (только при пересечении `BuyAlert.target_price`).
`_collect_emission_async` публикует `emission` start/end. Канал открыт на батч и
закрыт в finally (как `redis_client`). Публикация **best-effort** — недоступность
RabbitMQ не ломает сбор данных. Потребители — ДВЕ durable-очереди на одном
DIRECT-exchange `push.events` (fan-out по routing_key `push`): `push.notifications`
(сервис `push_service`, web push) и с 2026-07-21 `telegram.notifications` (сервис
`telegram_bot`). Продюсер не меняется от добавления второй очереди — см. разделы
«Web Push» и «Telegram».

### Калибровочный лог `signal_outcomes`

После публикации сигналов, для каждой уникальной комбинации `(quality_filter, enchant_filter)`
из watchlist-записей этого `(item_id, region)`, `_publish_signals` вызывает
`compute_signals_for_entry` ещё раз с `min_profit_margin_pct=0, exclude_less_than_amount=1`
(независимо от персональных настроек) и логирует найденные профитные лоты через
`_log_signal_outcomes` (`INSERT ... ON CONFLICT DO NOTHING` по `(item_id, region, lot_start_time)`
в таблицу `signal_outcomes`, см. `docs/DATABASE.md`). Комбинации с фильтрами обрабатываются
первыми — если один лот попадает под несколько комбинаций, в таблице остаётся запись с более
точным (не "средним по больнице") `ref`. Задача `app.tasks.analyzers.evaluate_signal_outcomes`
(раз в сутки) сверяет эти записи с `sales_history` для будущей калибровки констант `pricing.py`.

### Разовые задачи (цепочка при добавлении в watchlist)

| Задача | Модуль | Описание |
|--------|--------|----------|
| `collect_single_item(user_id, item_id, region)` | `app.tasks.collectors` | Снэпшот активных лотов |
| `collect_history_single(user_id, item_id, region)` | `app.tasks.collectors` | История продаж |
| `calculate_stats_single(item_id, region)` | `app.tasks.analyzers` | Пересчёт market_statistics |

`POST /watchlist/` запускает Celery chain: `collect_single_item → collect_history_single → calculate_stats_single`.  
Карточка заполняется за ~30–60 сек вместо ожидания планировщика (до 55 минут).

### `collect_history_single(user_id, item_id, region)` (Celery task)

Разовый сбор истории для одного предмета. Запускается сразу после добавления товара в watchlist, чтобы не ждать ближайшего планового запуска `collect_all_history`.

### `_collect_history_for_item(db, entry)`

Запрашивает историю продаж из API и сохраняет в `sales_history`.  
`price` из API — итоговая цена за весь лот, `price_per_unit = price // amount`.

**user_id:** записи сохраняются с `user_id = entry.user_id` (пользователь, чей watchlist вызвал сбор).  
`sales_history.user_id NOT NULL` — в отличие от `collected_data` и `market_statistics`.  
Дедупликация по `sale_time` работает **глобально** (без фильтра по user_id): первый коллектор сохраняет запись, остальные пропускают → данные не дублируются.

**Snapshot-history matching** — восстанавливает `lot_start` для каждой продажи:
- Для каждой новой продажи ищем лот в снэпшотах `collected_data` где:  
  `lot.buyoutPrice == sale.total_price` AND `lot.amount == sale.amount` AND `lot.endTime > sale_time`
- Лот присутствовал в снэпшоте ДО продажи и отсутствует ПОСЛЕ → выкупили
- Найденный `lot_start` сохраняется в `sales_history.additional_info`
- `время_на_рынке = sale_time - lot_start` — основа для прогноза времени продажи

---

## app/api/v1/endpoints/monitoring.py — история продаж

### `GET /monitoring/sales-chart/{item_id}?region=RU&hours=N`

Возвращает данные для графика истории продаж в карточке Избранного.

**Режим зависит от `hours`:**

| hours | mode | Что возвращает |
|-------|------|----------------|
| < 168 | `scatter` | Каждая продажа отдельно: `sale_time`, `price_per_unit`, `amount` |
| ≥ 168 (7д) | `daily` | Агрегат по дням: `min_price`, `avg_price`, `max_price`, `count` |

**Ответ:**
```json
{
  "mode": "scatter",
  "sales": [
    { "sale_time": "2026-06-01T14:23:00+03:00", "price_per_unit": 4000000, "amount": 1 }
  ],
  "days": [],
  "total_count": 39
}
```

Данные берутся из `sales_history` без фильтра по `user_id` — рыночная история публична для всех пользователей.

**Гейтинг по тарифу (Phase 0):** если запрошенный `hours` превышает максимум, разрешённый тарифом пользователя (`max_stats_hours()` в `app/core/tiers.py`), возвращается пустой результат (`sales: [], days: [], total_count: 0`), а не 403 — фронтенд (`SalesHistoryCharts.tsx`) различает «заблокировано тарифом» от «данных нет» через `user.stats_windows` (известно на фронте до запроса), не через содержимое ответа. Тот же гейт применён к `GET /monitoring/history/{item_id}` (используется не фронтендом напрямую, но публично доступен через API, дыра была идентичной).

> Это была изначально незащищённая дыра, обнаруженная после первого прохода реализации тарифов: маскировка добавлялась только в `GET /monitoring/item/{item_id}`, а графики «История продаж» идут отдельным путём через этот эндпоинт.

---

## app/core/tiers.py + app/tasks/tiers.py — тарифы (Phase 0)

`app/core/tiers.py` — центральная точка истины по лимитам тарифов (полная матрица — `docs/BUSINESS_LOGIC.md` §17). Ключевые функции:
- `get_tier_limits(user)` — лимиты для пользователя; `is_admin=True` обходит лимиты целиком независимо от `user.tier`. `watchlist_limit` в результате строится через `effective_watchlist_limit(user)` — учитывает override.
- `effective_watchlist_limit(user) -> int | None` — эффективный лимит карточек watchlist: `None` для `is_admin=True`; иначе `user.favorites_limit_override`, если задан (не `NULL`), иначе `TIERS[user.tier].watchlist_limit`. Override **заменяет** лимит тарифа целиком, не складывается с ним (см. `docs/BUSINESS_LOGIC.md` §17, подраздел «Override лимита избранного»). Используется в `get_tier_limits()` и при деактивации лишних карточек на смене/истечении тарифа — override переживает смену тарифа пользователя.
- `max_stats_hours(limits)` — максимум часов истории по самому широкому разрешённому окну (`{"24h":24, "48h":48, "7d":168, "30d":720}`), используется в `monitoring.py` для гейтинга графиков.
- `apply_tier_expiry(user, db)` — ленивое понижение до `base` при истёкшем `tier_expires_at`, вызывается из `get_current_user` (`app/core/dependencies.py`) на каждый авторизованный запрос. Использует `effective_watchlist_limit(user)` (не жёсткий лимит `base`) при деактивации лишних карточек — override не сбрасывается понижением тарифа.
- `deactivate_excess_watchlist(user_id, new_limit, db)` — деактивирует (`is_active=False`) карточки watchlist сверх нового лимита, оставляя активными самые старые по `created_at`. Вызывается при ленивом понижении, в `sweep_expired_tiers`, при ручной смене тарифа админом (`POST /admin/users/{id}/tier`) и при установке/снижении `favorites_limit_override` через `POST /admin/users/{id}/favorites-limit-override`, если новый эффективный лимит меньше текущего количества активных карточек.

`app/tasks/tiers.py` — Celery task `sweep_expired_tiers` (beat `crontab(hour=3, minute=30)`): SQL-выборка пользователей с `tier != 'base' AND tier_expires_at < now()`, для каждого — `deactivate_excess_watchlist` + понижение до `base`. Дополняет ленивое понижение — гарантирует, что админка не показывает устаревший тариф у давно неактивных пользователей. Не обращается к Stalcraft API.

`POST /admin/users/{user_id}/favorites-limit-override` (`backend/app/api/v1/endpoints/admin.py`, `Depends(get_current_admin)`) — устанавливает или снимает `User.favorites_limit_override` (`{"override": int | None}`, `Field(None, ge=0)`). Если новый эффективный лимит меньше текущего количества активных карточек пользователя — вызывает `deactivate_excess_watchlist`. `set_user_tier` обновлён аналогично: при смене тарифа лишние карточки деактивируются по `effective_watchlist_limit(user)`, а не по жёсткому лимиту нового тарифа — override переживает смену тарифа.

`telegram_bot/bot.py::notify_profitable_lots` — третье условие в фильтре получателей: `user.is_admin or get_tier_limits(user).telegram_notifications` (помимо существующих `telegram_chat_id IS NOT NULL` и `user_settings.notify_telegram`). Гейтит только отправку уведомлений, не привязку аккаунта. С 2026-07-06 тело цикла `for entry in watchlist:` обёрнуто в try/except с per-entry логированием — сбой одной watchlist-записи (например, транзиентная ошибка БД) не прерывает обработку остальных записей и пользователей в текущем 15-секундном цикле.

---

## «Лента артефактов» — раздел `/app/feed` (2026-08-03)

> **История двух удалённых попыток (контекст, почему третья устроена иначе).**
> `GET /monitoring/feed` и конвейер `global_scanner` (таблицы `global_item_scan` /
> `user_feed_exclusion`) удалены 2026-06-07; вторая попытка (`feed_watchlist`, фоновый
> `feed_collector.py`, 2026-06-09) убрана 2026-06-11. Оба раза причина одна: выгодность
> считали от `avg_price_24h` — средней цены **выставленных** лотов, а не реальных сделок.
> Подробности — `docs/CHANGELOG.md`.
>
> **Третья реализация метрику не изобретает:** она переиспользует те же функции
> `services/analytics/pricing.py`, что питают карточку «Избранного» и Telegram-бота
> (`compute_reference` / `weighted_reference` / `make_sell_options` / `evaluate_lot_profit` /
> `classify_risk` / `COMMISSION` / `RISK_MARGIN_MULT`). Опора — медиана **сделок** 7 д,
> взвешенная по свежести. Задача стала решаемой ещё и потому, что артефактов в каталоге
> всего ~103 против 2328 предметов целиком. ТЗ — `docs/tasks/artifact-feed.md`,
> формулы — `docs/BUSINESS_LOGIC.md` §18.
>
> **Объём сужен пользователем 2026-08-04 (ТЗ, §Ревизия 4).** У ленты **нет уведомлений**:
> тип события `feed_lot`, продюсер в `feed_collector.py`, оба консьюмера, три колонки
> `user_settings` (`feed_notify_push` / `feed_notify_telegram` / `feed_min_profit_percent`),
> ручка `GET /feed/signals` и артефактные карточки в полосе сигналов **удалены из кода**.
> Лента — отдельный раздел, мониторинг ведётся с портала. Полоса сигналов вернулась к
> прежнему поведению: только «Избранное».
>
> ⚠ **Набор больше не только артефакты (2026-08-17, `docs/tasks/feed-gear-expansion.md`).**
> **103 → 382 предмета:** артефакты + снаряжение рангов veteran/master/legend
> (`weapon` / `attachment` / `armor` / `backpacks`) + все «части предметов» + премиум и
> сезонные пропуска. Название раздела осталось прежним.

### app/services/feed/scope.py — единственный источник набора ленты

До 2026-08-17 маска `category LIKE 'artefact%'` была зашита в **шести** местах (сборщик ×2,
`variant_stats`, `/feed/summary`, `backfill_artifact_history`, `reconstruct_lot_history`), и
любое расширение набора означало шесть независимых правок. Разъехавшиеся копии — это молча
пустая лента по части предметов, поэтому правило живёт здесь и больше нигде.

Предмет входит в набор, если он торгуется **и** попадает в одну из групп:

| Группа | Правило | Торгуется / кандидатов (прод, 2026-08-17) |
|---|---|---|
| `parts` | `name_ru ILIKE 'Часть%'`, любой ранг | 55 / 123 |
| `pass` | `name_ru ILIKE 'Премиум на %'` или `'Сезонный пропуск%'` | 10 / 12 |
| `artefact` | `category LIKE 'artefact%'` | 103 / 104 |
| `weapon` | `category LIKE 'weapon%'` + `color ∈ FEED_RANKS` | 111 / 249 |
| `attachment` | то же по `attachment%` | 68 / 137 |
| `armor` | то же по `armor%` | 33 / 75 |
| `backpacks` | то же по `backpacks%` | 2 / 10 |

- **Порядок `FEED_GROUPS` = приоритет:** правила по имени идут первыми, а из категорийных
  правил шаблоны имени исключены. Группы обязаны разбивать набор **без пересечений** —
  группа служит и фильтром `/feed/lots?category=`, и счётчиком чипа в `/feed/filters`.
- **`FEED_RANKS = rank_veteran / rank_master / rank_legend` действует ВНУТРИ категорий
  снаряжения.** Одним предикатом по рангу набор не описать: в категории `other` 361 предмет
  с этими рангами — почти сплошь косметика (облики, скины, эмоции). Премиум и пропуска заданы
  шаблонами имени ещё и потому, что пропуска пришли разовым импортом с `color = NULL`.
- **Торгуемость — строгий `on_auction IS TRUE`**, а не `IS NOT FALSE`: предмет с `FALSE`/`NULL`
  не даст ни одной строки, а бюджет API на его опрос потратится. Следствие: новый предмет
  после `refresh-catalog` приходит с `NULL` и в ленту не попадёт, пока не отработает
  `POST /admin/audit-auction-status`. `feed_scope_clause(tradable=False)` — только для разбора
  **исторических** данных (снапшоты восстановления): снятый с торгов предмет месяц назад
  торговался.
- **`feed_item_class(category)` → `artefact` / `gear`** — измерение кривой дожития
  (`docs/DATABASE.md`, `sale_survival.class`). Тот же предикат в сыром SQL — `class_case_sql()`;
  расхождение означало бы, что кривая считается по одному разбиению, а читается по другому
  (закрыто тестом `test_class_sql_matches_python`).
- **Замер подтвердил свойство рынка, а не дефект отбора:** чем выше ранг, тем реже предмет
  торгуется (weapon veteran 49 %, master 38 %; armor master 19 %; attachment legend 0 из 5) —
  высокотировая экипировка выменивается и апгрейдится, а не покупается.

### app/tasks/feed_collector.py — четыре Celery-задачи

**`collect_artifact_lots`** (beat `crontab(minute="*")`) — обход набора ленты
(`feed_scope_clause()`, 382 предмета) и перезапись `feed_lots`.

Ключевые константы (**сверены с `feed_collector.py` 2026-08-29**; калибровка на проде
пройдена — замеры 2026-08-07 / 08-19 / 08-21, см. `docs/CHANGELOG.md`):

```python
FEED_BUDGET_UNITS_PER_MIN = 200   # потолок расхода за прогон (50% лимита 400)
FEED_RATE_GUARD_UNITS     = 340   # суммарный расход системы выше -> цикл прерывается
FEED_LOTS_PAGE_LIMIT      = 200   # максимум, который принимает /lots
FEED_LOTS_REQUEST_COST    = 2     # = TokenCost.LOTS
FEED_MAX_PAGES_PER_ITEM   = 10    # потолок 2000 лотов на предмет
FEED_REQUEST_DELAY        = 0.3   # секунд между страницами
FEED_COLD_EVERY_N_CYCLES  = 5     # холодные артефакты обходим каждый N-й цикл
FEED_HOT_SALES_PER_DAY    = 1.0   # горячий, если max(sales_per_day) варианта >= порога
FEED_HOT_MIN_LOTS_TOTAL   = 200   # ...или master_items.lots_total >= порога
FEED_MAX_PROFIT_PCT       = 1000.0  # выше -> глитч, лот не сохраняем
FEED_STALE_ROW_HOURS      = 1     # уборка осиротевших строк feed_lots
FEED_CYCLE_JITTER_SEC     = 10    # случайное смещение старта цикла (до взятия лока)
FEED_HISTORY_JITTER_SEC   = 30    # то же для часовой задачи истории
FEED_ITEM_RETRIES         = 2     # ретраи транзиентной ошибки на уровне предмета
FEED_ITEM_FAIL_MAX        = 3     # подряд идущих отказов -> предмет паркуется
FEED_ITEM_FAIL_TTL        = 3600  # TTL счётчика отказов feed:scan:fail:{item}
FEED_ITEM_PARK_TTL        = 900   # на сколько припаркованный предмет уходит из очереди
```

- **Полная пагинация** `/lots` по `data["total"]` — принципиальное отличие от
  `collectors._collect_lots_for_item`, который берёт первые 200 лотов и сортирует их по цене
  уже **после** получения (у артефакта с 800 лотами первая страница гарантированно пропустит
  лучшие предложения).
- **Защита от наложения:** `SET feed:scan:lock NX EX 300` в начале, снятие в `finally`.
- **Планировщик бюджета** `plan_run(items, budget_units)` — чистая функция: предмет берётся
  **целиком или не берётся вовсе** (частичная пагинация даёт неполный срез).
- **Предохранитель по фактическому расходу:** перед каждым предметом читается
  `max(текущая минута, предыдущая полная минута)` из `stalcraft:requests:minute:*`;
  превышение `FEED_RATE_GUARD_UNITS` → `break`. Ядро `rate_limiter.py` не менялось.
- **Допуск по трём тирам** (с 2026-08-21, ТЗ `docs/tasks/feed-multi-tier-admission.md`):
  `evaluate_lot_profit` вызывается с `tiers=TIER_ORDER` и берёт лот, выгодный **хотя бы по
  одному** сценарию продажи, помечая его первым подошедшим (`feed_lots.tier_used`). До этого
  допуск решал один тир `fast`, и лот дешевле опоры, но дороже `ref × 0.893`, отбрасывался
  целиком. Замер на проде: лента 225 → 799 строк, впервые появились оружие, обвесы и броня
  (65 строк, из них 62 — тира `premium`: на рынке снаряжения дисконта нет, прибыль возникает
  только при продаже выше опоры).
- **Два темпа:** горячие обходятся каждый цикл, холодные — каждый `FEED_COLD_EVERY_N_CYCLES`-й.
  Порядок очереди — по `feed:scan:last` ASC, NULL первыми.
- **Асимметрия допуска и обхода — намеренная, проверена замером.** В ленту допускаются три
  тира, а горячим предмет делает **только `fast`**: порог `_load_observed_yield` —
  `FAST_RATIO`. При выкатке его подняли до `NORMAL_RATIO` (цена `normal` продаётся в 74.5 %
  случаев против 81.3 % у `fast` — выглядело настоящей выгодой) и **вернули в тот же день**:
  горячих стало ~143 из 383, при неизменном бюджете очередь перестала разгребаться за цикл,
  `deferred` вырос 6 → 70, круг растянулся до ~13 минут. После отката `deferred` 70 → 37.
- **Холодный предмет из ленты НЕ исчезает.** `delete_stale_rows` удаляет строки предмета
  только когда его обходят заново, поэтому строки холодного живут до следующего обхода
  (каждый `FEED_COLD_EVERY_N_CYCLES`-й цикл, ~15 мин — сильно раньше `FEED_STALE_ROW_HOURS`).
  Он виден в ленте всеми тремя тирами, просто его данные обновляются реже. Оружие и броня
  попадают в ленту именно так: почти все их строки — тира `premium`, а такие предметы
  холодные при любом варианте порога. Цена — часть выгодных лотов не застаём: лот живёт
  минуты.
- **Общий кэш:** после обхода предмета вызывается `api_cache.set_lots(...)` — `GET /lots/{id}`
  по артефакту не порождает своего запроса к внешнему API.
- **Идентичность лота:** `lot_key = lot_identity_key(lot)` = `startTime|qlt|ptn|buyoutPrice|amount`.
  Один `startTime` ключом быть не может: точность API — секунды, у предмета регулярно висят
  **разные** лоты с одинаковым `startTime` (подтверждённый пример `wg53`). Два таких лота в
  одном батче апсерта роняли весь цикл (`CardinalityViolationError: ON CONFLICT DO UPDATE
  command cannot affect row a second time`) — это был блокер P1. Второй уровень защиты,
  независимый от схемы ключа, — `dedupe_rows(rows)`: схлопывает совпавшие
  `(item_id, region, lot_key)` перед `INSERT`, побеждает последняя строка.
- **Запись:** upsert по `(item_id, region, lot_key)`, `first_seen_at` только при вставке;
  после предмета — `DELETE ... WHERE seen_at < cycle_started_at`; коммит после каждого
  предмета.
- **Отказоустойчивость предмета:** `safe_scan_item` ловит транзиентную ошибку
  (`FEED_ITEM_RETRIES` + бэкофф), при исчерпании — `note_item_failure` инкрементит
  `feed:scan:fail:{item_id}`; после `FEED_ITEM_FAIL_MAX` предмет **паркуется** — в
  `feed:scan:last` пишется метка из будущего (`cycle_started_at + FEED_ITEM_PARK_TTL`), и он
  уходит в конец очереди на 900 с. Без парковки предмет без обновлённого `feed:scan:last`
  встаёт **первым** в следующем цикле и жжёт лимит API своим отказом каждые 60 с. Успешный
  обход снимает счётчик (`clear_item_failures`). Ошибка одного предмета цикл не роняет.
- **Лог цикла** (вход калибровки): `feed cycle #<n>: items_planned=… items_done=…
  items_failed=… pages=… units=… elapsed=…s deferred=… guard_trips=… rows_upserted=…
  rows_deleted=…` и `feed sweep: полный круг за …с`.

**`collect_artifact_history`** (beat раз в час на :15) — постраничный `/history` по **всем
предметам набора** до первой известной продажи либо `HISTORY_BACKSTOP_PAGES = 3`; запись с
**`user_id = NULL`**, `additional_info` приоритетно из `record["additional"]`,
`on_conflict_do_nothing` по `uq_sales_history_sale`. Снэпшот-матчинг `lot_start` **не
делается** (у предметов вне watchlist нет `collected_data`) — следствие отражается в
`stats_confidence` строки ленты.

⚠ **Расход этой задачи вырос пропорционально набору (2026-08-17):** 382 предмета вместо 103,
то есть окно часовой дельты растянулось с **~4 до ~13 минут** каждый час. Средняя нагрузка за
час остаётся низкой (задача разовая, с `HISTORY_ITEM_DELAY` и джиттером), но окно, в котором
она соседствует со свипом ленты и watchlist, стало втрое длиннее. Предохранитель прежний:
`FEED_RATE_GUARD_UNITS = 340` прерывает **цикл ленты** по фактическому расходу минуты, так
что худшее следствие наложения — растянутый интервал обновления, а не 429. Проверить по
`GET /admin/stats` при первом прогоне на проде.

Без этой задачи у предметов вне чьего-то «Избранного» истории продаж нет вовсе:
`sales_history` исторически наполнялся только по watchlist-парам. По снаряжению истории в базе
нет совсем — до разового бэкфилла (`backfill_artifact_history.py`) у его вариантов не будет
`ref_price`, и лента отбракует все лоты.

**`calculate_artifact_variant_stats`** (beat :14,:24,:34,:44,:54) — тонкая Celery-обёртка над
`services/analytics/variant_stats.py`.

**`resolve_lot_observations`** (beat :13,:28,:43,:58) — резолвер исходов наблюдений, см.
подраздел ниже.

#### Наблюдения за лотами (`lot_observations`, P1-4 фаза A)

Сбор идёт **в том же проходе**, что скоринг ленты, и внешний API не трогает вовсе.

```python
LOT_OBS_UPSERT_CHUNK             = 500   # как UPSERT_CHUNK в variant_stats.py
LOT_OBS_RESOLVE_DELAY_HOURS      = 2     # отставание резолвера от last_seen_at
LOT_OBS_RESOLVE_BATCH            = 5000  # строк за один прогон резолвера
LOT_OBS_EXPIRE_TOLERANCE_MINUTES = 30    # допуск к end_time при разборе expired
LOT_OBS_RETENTION_DAYS           = 30    # удаление закрытых строк в delete_old_data
```

- **`observation_rows(item_id, region, lots, variants, seen_at)`** — строки по **всем** лотам
  среза, а не по выгодным: кривая дожития, построенная только по прибыльным (то есть дешёвым)
  лотам, систематически завысит вероятность продажи. Не фильтруются и неликвидные (< 2 ч до
  конца) — это как раз тот случай, ради которого различаются `expired` и `withdrawn`.
  Пропускаются только лоты без `buyoutPrice` / `amount` / `startTime` — по ним нечего наблюдать.
- **`variant_queues(lots, now)`** — очередь по цене внутри каждого варианта `(qlt, ptn)` за один
  проход по срезу: `queue_rank` = 1 + число живых лотов **строго** дешевле, `cheaper_units` =
  Σ `amount` тех же лотов, `variant_live_lots` — знаменатель. Ранг **соревновательный**: у лотов
  с одинаковой ценой он один и тот же, иначе порядок внутри группы пришлось бы доопределять
  произвольно и одно и то же состояние рынка давало бы разные числа. «Живой» = ликвидный по
  общему `_is_liquid` (≥ 2 ч до конца): лот в последние два часа очередь покупателю не создаёт,
  у него все три поля `NULL`, а не 0. Стоимость — ~1 мс на предмет с 1160 лотами.
- **`upsert_lot_observations`** — апсерт по `(item_id, region, lot_key)` чанками; обновляется по
  сути только `last_seen_at` (`observation_update_columns`). Заморожены `first_seen_at`,
  `ref_price_at_seen`, состояние стакана и поля исхода: это снимок условий, в которых лот был
  выставлен.

**Резолвер `_resolve_observations`** берёт строки `outcome IS NULL AND last_seen_at <
resolve_cutoff(now)` по `ix_lot_obs_pending`, одним запросом поднимает сделки всей порции и
раскладывает их по варианту (`variant_key`), затем:

- **`classify_outcome(obs, sales, used_sale_ids)`** → `(исход, id сделки)`. Сделка
  **расходуется**: берётся самая ранняя подходящая из ещё не занятых. Раньше искалась любая
  подходящая и не расходовалась — одна продажа помечала `sold` **все** неразличимые наблюдения
  варианта (та же цена лота и количество). Совпадение сделки — `sale_matches`: `total_price ==
  buyout_price`, `amount == amount`, `sale_time ∈ [first_seen_at, last_seen_at + 2 ч]`.
- **`resolve_batch(rows, sales_by_variant, used_sale_ids)`** — раздача **детерминирована** и не
  зависит от плана запроса: наблюдения перебираются от старейшего (`first_seen_at`, затем `id`),
  сделки внутри варианта — от ранней (`sale_time`, затем `id`). `used_sale_ids` на входе —
  сделки, израсходованные прошлыми прогонами (поднимаются диапазоном `matched_sale_id` по
  частичному уникальному индексу, без раздувания списка параметров). Без фиксированного порядка
  тот же набор строк давал бы разные исходы от прогона к прогону.
- Запись: `sold` — bulk UPDATE по первичному ключу (у каждой строки свой `matched_sale_id`),
  `expired` / `withdrawn` — по спискам id. Лог прогона — распределение исходов.

**Что дал переход на расход сделок (прод, 2026-08-16):** 3198 недостоверных меток сброшены и
переклассифицированы, итоговое распределение `sold` **73.2 %** / `withdrawn` **16.3 %** /
`expired` **10.4 %** против 77.9 / 14.7 / 7.4 со сломанным матчем. Смысл — в
`docs/BUSINESS_LOGIC.md` §19.

**Redis-ключи ленты:** `feed:scan:lock` (лок цикла, NX EX 300), `feed:scan:last:{item_id}`
(ISO-время последнего успешного обхода, TTL 24 ч; у припаркованного предмета — метка из
будущего), `feed:scan:fail:{item_id}` (счётчик подряд идущих отказов, TTL 1 ч),
`feed:scan:cycle` (счётчик прогонов — определяет темп холодных), `feed:scan:sweep`
(`"{цикл}:{unix_ts}"` начала текущего полного круга). Состояние держится в Redis сознательно: оно операционное, потеря безвредна, а UPDATE
382 строк каталога каждую минуту — лишняя запись в таблицу, которую читают все разделы.

### app/services/analytics/variant_stats.py — статистика вариантов

`calculate_artifact_variant_stats(db, region, now=None) -> dict` пересчитывает
`artifact_variant_stats` по всем вариантам всех предметов набора:

1. Один SQL-запрос: продажи всех предметов набора (`feed_scope_clause()`, а не маска
   `artefact%`) за 30 д.
2. Группировка по `(item_id, region, qlt, ptn)` **в Python** — `variant_key(additional_info,
   master)` поверх общего `pricing.resolve_variant_key()`: у артефакта `qlt` берётся из
   `additional.qlt` (отсутствие = 0), у снаряжения `additional.qlt` нет вовсе и качество
   приходит из `master_items.color` (`_COLOR_TO_QLT`). Та же функция вызывается сборщиком по
   лоту — **обе стороны ключа обязаны считать одинаково**, иначе продажи ветеранского ствола
   лягут в вариант `(0, 0)`, сборщик пойдёт искать `(3, 0)`, и лента по снаряжению вернёт ноль
   строк без единой ошибки в логах. Вариант без сделок за 30 д не создаётся, существующий без
   сделок — удаляется.
3. На вариант — **та же последовательность вызовов, что в `profitable_lots.compute_signals_for_entry`**:
   `weighted_reference` → `compute_reference` (без `median_now`/`current_min`: живых лотов
   здесь нет) → волатильность (при ≥ 5 сделках) → `classify_risk` → `make_sell_options` →
   `_calculate_batch_stats` → `_avg_sell_time_from_buyouts`. `ref_info is None` → вариант
   пишется с `ref_price = NULL` и в скоринге пропускается. Так же трактуется опора **ниже
   пола по данным** (`ref_info["below_floor"]`, эффективный вес < `MIN_REF_WEIGHT = 5`):
   `ref_price` и `sell_options` пишутся `NULL`, а `ref_source`/`ref_confidence`/`ref_samples`
   сохраняются — иначе «мало данных» не отличить от «сделок не было вовсе».
   В `make_sell_options` прокидывается **класс предмета** (`feed_item_class(category)`), чтобы
   снаряжение не читало артефактную кривую дожития.
4. Апсерт по `(item_id, region, qlt, ptn)` чанками; numeric-поля — через `market_stats._clamp_pct`.

Сопутствующий рефактор в `market_stats.py`: извлечение пар «часы на рынке → цена» вынесено из
`_calculate_sell_options` в общий `extract_time_price_pairs(sales)` (поведение не менялось,
формула не форкается).

### app/api/v1/endpoints/feed.py — четыре ручки

Префикс `/feed`, tag `Feed`. Регион — только `settings.stalcraft_region` (RU в v1).
Персональный порог видимости читается из `user_settings.min_profit_margin_percent` при
каждом запросе и применяется как `FeedLot.margin_adj_pct >= порог`.

| Ручка | Гейт | Кэш | Что делает |
|---|---|---|---|
| `GET /feed/lots` | **нет** | витрина — Redis TTL 30 с | Ветвится по тарифу: `feed_rows_limit is None` → полная лента (фильтры `item_id`/**`category`**/`qlt`/`ptn`/`min_profit_pct`/`max_buyout`/`min_amount`/`risk`, 7 сортировок, серверная пагинация 25/50/100, `total_count`). Иначе → фиксированная витрина из `feed_rows_limit` строк, где `sort`/фильтры/`page`/`page_size` **игнорируются**. Списочные фильтры — не больше `FEED_MAX_LIST_VALUES = 50` значений (422) |
| `GET /feed/variant/{item_id}?qlt=&ptn=[&region=]` | **нет** | — | Статистика варианта для карточки артефакта (`ArtifactModal` → `LotStatCard`). Ответ — тот же `MonitoringItemResponse`, что у `/monitoring/item`, окна режет тот же `_mask_stats_windows`. Одна строка `artifact_variant_stats` по индексу `uq_artifact_variant`, нет строки → 404 |
| `GET /feed/summary` | `feed_access` | Redis TTL 60 с | Сводка 24 ч: `profitable_lots`, `avg_profit_pct`, `total_profit`, `sales_24h`, `items_tracked`, `best_lot`, `snapshot_at` |
| `GET /feed/filters` | `feed_access` | — | Счётчики для чипов: предметы, качества, заточки, **группы набора** (`categories[].value` — ключ группы `artefact`/`weapon`/`attachment`/`armor`/`backpacks`/`parts`/`pass`, подпись — `FEED_GROUP_LABELS`). Все — с учётом персонального порога, иначе чипы обещали бы строки, которых пользователь не увидит |

**Фильтр `category` — серверный, и это обязательное условие расширения набора (2026-08-17).**
Раньше фронт эмулировал группы списком `item_id[]`, который упирается в
`FEED_MAX_LIST_VALUES = 50`: на 382 предметах механизм ломается физически. Значения проверяются
против `FEED_GROUPS` (неизвестная группа → 422), фильтр разворачивается в подзапрос
`MasterItem.item_id WHERE feed_groups_clause(...)` — предметов сотни, подзапрос по
`ix_master_category` дешёвый. Группа для подписи строки берётся тем же `feed_item_group()`:
подпись и фильтр обязаны считаться по одному правилу.

Ещё одно следствие расширения: **`items_tracked` в `/feed/summary` сменил семантику** —
считается по строгому `on_auction IS TRUE` вместо прежнего `IS NOT FALSE`, поэтому число
станет меньше. Это не регресс, а отказ тратить бюджет API на предметы с непроверенной
торгуемостью.

Ключи кэша включают порог пользователя (и лимит тарифа для витрины), чтобы пользователи с
разными настройками не делили выдачу: `feed:showcase:{region}:{int(threshold)}:{rows_limit}`,
`feed:summary:{region}:{int(user_min)}`. Порог витрины предварительно квантуется **вниз**
шагом `FEED_SHOWCASE_MIN_STEP = 5` (`showcase_threshold`): он входит и в `WHERE`, и в ключ
кэша, поэтому без квантования лимитированный тариф перебором порога собирал бы ленту по
строке, а каждый новый ключ ещё и обходил бы TTL 30 с, пересчитывая `percentile_cont` заново.
Вниз, а не вверх — округление вверх скрыло бы строки, на которые пользователь имеет право по
собственной настройке. Сама настройка `min_profit_margin_percent` валидируется на сервере
(`SettingsUpdate`, `Field(ge=0, le=100)`), а не только клампом в UI.

**Требование безопасности (не оптимизация):** негейтированные ручки читают **только**
готовые таблицы (`feed_lots` + join `master_items`, `artifact_variant_stats`); никаких вызовов `stalcraft_client`,
`variant_stats`, `market_stats`, `api_cache.get_or_fetch_*`; на пустой таблице — пустой ответ
без пересчёта. Прямой урок `get_watchlist_suggestions`: негейтированный эндпоинт, способный
запустить тяжёлый пересчёт, — DoS-вектор (замечание security-ревью 2026-07-24).

> Запланированная в Ревизии 1 отдельная ручка `GET /feed/teaser` **не реализована**:
> Ревизия 2 свела оба пути к данным в одну негейтированную `/feed/lots`, ветвящуюся по тарифу
> (два пути к одним данным с разными правилами неизбежно разъехались бы).

### Уведомлений у ленты нет (сужение объёма 2026-08-04)

Раздел смотрят **напрямую с портала**. `collect_artifact_lots` ничего не публикует в
`push.events`, консьюмеры типа `feed_lot` не знают, дедуп-ключей `feed_push_sent:*` /
`feed_tg_sent:*` не существует. Удалены: продюсер (`FeedRecipient`, `feed_recipient`,
`select_new_lots_for_user`, `feed_lot_event`, `publish_new_lot_events`,
`FEED_NOTIFY_MAX_PER_CYCLE`), обработчики в `push_service/consumer.py` и
`telegram_bot/bot.py`, параметр `setting_attr` в `_load_user_gate` обоих консьюмеров
(сигнатура откачена к прежней), три колонки `user_settings`. Из `upsert_feed_rows` ушёл
`RETURNING (xmax = 0)` и счётчик `rows_new` в логе цикла — они существовали только ради
уведомлений.

Соответственно `feed_access` теперь значит **только «полная лента»** (плюс гейт
`/feed/summary` и `/feed/filters`); прав на уведомления за ним больше нет.

**Трансляция «Избранного» в сигналы не тронута:** полоса сигналов (`GlobalFeed` /
`MobileSignals`) работает по watchlist ровно как раньше, а `profitable_lot` / `buy_alert` /
`emission` по-прежнему идут через `push.events` в оба консьюмера.

### Побочное изменение за пределами ленты: истёкший тариф и уведомления

`get_tier_limits` (и `effective_feed_rows_limit` / `effective_watchlist_limit`) берут тариф
через `current_tier(user)` — то есть учитывают истёкший `tier_expires_at` через
`is_tier_expired`, не дожидаясь ленивого понижения в `apply_tier_expiry` или ночного
`sweep_expired_tiers`. Правка вносилась по замечанию security-ревью про ленту, но действует
на **все** тарифные проверки: фоновые консьюмеры (`push_service`, `telegram_bot`) читают
пользователя из БД мимо `get_current_user`, поэтому раньше уведомления `profitable_lot` и
`buy_alert` продолжали уходить по истёкшей подписке до ближайшего входа пользователя или
ночного sweep. Теперь — не уходят.

### app/scripts/backfill_artifact_history.py — разовый бэкфилл

`docker compose exec backend python -m app.scripts.backfill_artifact_history --days 30`.
По образцу `backfill_sales_qlt.py`: `HISTORY_PAGE_LIMIT=200`, `BACKFILL_PAGE_DELAY=1.0`,
`BACKFILL_MAX_PAGE_RETRIES=5`, предварительная смета расхода через `limit=1` + подтверждение
(`--yes`). **Без бэкфилла в первый день у ленты нет ни `ref`, ни волатильности — т.е. ни
одной строки.** Запуск на проде — только после подтверждения пользователя (расходует лимит
залпом, помнить инцидент 429 от 2026-06-29).

---

## app/services/cache/api_cache.py — ApiCache

Redis-кэш для ответов Stalcraft API. Снижает количество реальных запросов к API.

**TTL:**
- Активные лоты (`/lots`): 5 минут
- История продаж (`/history`): 60 минут

**Ключи Redis:**
- `stalcraft:cache:v2:{region}:{item_id}:lots`
- `stalcraft:cache:v2:{region}:{item_id}:history`

**Методы:**
- `get_or_fetch_lots(region, item_id)` — главный метод: кэш → API → кэш
- `set_lots / set_history` — записать в кэш (вызывается worker-ом после сбора)
- `invalidate_lots` — сбросить кэш лотов

**Поток данных:**
1. Celery worker собирает лоты → сохраняет в PostgreSQL + обновляет Redis-кэш
2. `GET /api/v1/lots/{item_id}` → читает из Redis-кэша → если пуст, идёт в API

---

## app/api/v1/endpoints/lots.py — быстрый поиск лотов

`GET /api/v1/lots/{item_id}?region=RU`

Возвращает активные лоты без добавления товара в watchlist.  
Данные берутся из Redis-кэша (TTL 5 мин). Поле `from_cache` в ответе показывает источник.

Лоты в ответе:
- Отсортированы: сначала ликвидные (> 2ч), потом по цене
- Поле `is_expiring = true` если лоту осталось < 2ч
- Поле `hours_remaining` — сколько часов осталось до истечения

---

## app/core/rate_limiter.py — TokenBucketRateLimiter

Token Bucket алгоритм для соблюдения лимита Stalcraft API (**400 запросов/мин**, verified 2026-06-07).

**Реальные параметры API:**
- Лимит: **400 запросов в минуту** (не 100 токенов!)
- Period: **60 сек ровно**
- Стоимость: /lots=2, /history=2, /emission=1
- Отслеживание: Headers `x-ratelimit-limit`, `x-ratelimit-remaining`, `x-ratelimit-reset`

**Хранение в Redis:**
- Ключ: `stalcraft:rate_limit`
- Поля: `tokens` (текущий остаток), `last_refill` (unix timestamp)
- TTL: 120 секунд

**Lua скрипт** обеспечивает атомарность: проверка и списание в одной операции — нет гонки при нескольких воркерах.

При недоступности Redis переключается на **in-memory fallback** (один процесс, без гарантий при нескольких воркерах).

`acquire()` принимает опциональный параметр `redis_client` (2026-07-06): `collect_all_active_lots` создаёт один shared `aioredis`-клиент на весь батч и передаёт его сюда (а также в `_publish_signals`) — вместо нового TCP-соединения на каждый вызов (до 100+ хендшейков за 20-секундный батч). По умолчанию `None` — прежнее поведение (собственное соединение) для всех вызовов вне батча, например `collect_all_history`.

**Минутный счётчик потребления (для админ-статистики):**
- Ключ: `stalcraft:requests:minute:{unix_minute}` (например `stalcraft:requests:minute:29234567`)
- При каждом успешном `acquire()` тот же `_LUA_ACQUIRE` атомарно делает `INCRBY needed` + `EXPIRE 120` на этот ключ — без отдельного round-trip к Redis, в той же транзакции, что списание токенов из bucket
- Метод `get_consumption_stats()` читает текущий минутный ключ, возвращает `{"requests_current_minute": int|None, "capacity_per_minute": 400, "source": "redis"|"fallback"}`
- Показывает только текущую минуту, без часовой/исторической агрегации (осознанно упрощённый скоуп — см. `docs/tasks/admin-stats.md`)
- Используется эндпоинтом `GET /admin/stats` (`backend/app/api/v1/endpoints/admin.py`) для карточки «Rate limit Stalcraft API» в `AdminPage.tsx`

---

## app/api/v1/endpoints/admin.py — GET /admin/stats

Гейтится `Depends(get_current_admin)`. Отдаёт агрегатные метрики для блока статистики в `AdminPage.tsx` одним round-trip:

- `users_by_tier: dict[str, int]` — `GROUP BY User.tier`, с явным zero-fill: словарь инициализируется `{tier: 0 for tier in TIERS}` и затем дополняется реальными счётчиками — гарантирует все 4 тарифа в ответе (с `0`, если по тарифу пока нет пользователей), а не только встретившиеся в `GROUP BY`. Фикс 2026-06-28 (карточка «Тарифы» в `AdminPage.tsx` изначально показывала только тарифы, у которых есть хотя бы один пользователь).
- `users_online_now: int` — `User.last_seen >= now() - ONLINE_THRESHOLD_MINUTES` (тот же порог, что в `GET /admin/users`)
- `users_active_today: int` — количество пользователей с `last_seen` после начала **текущих суток по московскому времени** (`timezone(timedelta(hours=3))`, тот же паттерн, что в `market_stats.py`) — календарный день МСК, не скользящие 24ч.
- `users_active_week: int` — количество пользователей с `last_seen` за последние 7×24 часа (скользящее окно от `datetime.now(timezone.utc)`, без привязки к календарной неделе — для скользящего окна MSK-сдвиг не имеет значения).
- `users_telegram_linked: int` — количество пользователей с `telegram_chat_id IS NOT NULL`. Это единственный достоверный признак реального подключения Telegram-бота (`telegram_username` сам по себе подключение не доказывает) — тот же признак использует `GET /telegram/status` (`telegram.py`).
- `unique_watchlist_pairs: int` — `DISTINCT (item_id, region) WHERE is_active=true`, та же семантика дедупликации, что в коллекторе (`collectors.py`)
- `total_watchlist_entries: int` — общее число активных записей `user_watchlist` (для контраста с уникальными парами)
- `rate_limit: dict` — результат `rate_limiter.get_consumption_stats()`

Фронтенд (`AdminPage.tsx`) грузит этот эндпоинт один раз при монтировании страницы (`loadStats()`) — без поллинга, снэпшот на момент открытия.

`UserAdminResponse` (`GET /admin/users`) дополнен полем `telegram_chat_id: int | None` (рядом с уже существующим `telegram_username`) — заполняется в `list_users`. Используется как раздельный источник данных от `telegram_username`: таблица пользователей в `AdminPage.tsx` показывает именно `telegram_username` (введённый юзернейм), а агрегатная метрика `users_telegram_linked` выше — `telegram_chat_id` (факт подключения бота). Это намеренная асимметрия между отображением в таблице и подсчётом статистики, не баг.

Добавлены 2026-06-28 — устранение пробела, см. `docs/tasks/admin-stats-gaps.md`.

---

## app/tasks/audit.py — audit_auction_status (бэкфилл торгуемости)

Разовая Celery-задача (не непрерывный опрос): пробивает каждый `item_id` из
`master_items` через Stalcraft API и записывает реальный статус торгуемости в
`master_items.on_auction`. Заменяет неверную эвристику по `bind_state` (привязка ≠
торгуемость). ТЗ + расследование — `docs/tasks/audit-on-auction-status.md`.

**Критерий классификации** (`_classify_item`, экономия запросов — `/history` первым):
1. `/history` (cost 2): `history_total > 0` → `on_auction = TRUE`, `/lots` НЕ запрашивается
   (`lots_total = NULL`). История продаж = торгуется (в т.ч. редкие/сезонные без активных лотов).
2. иначе `/lots` (cost 2): `lots_total > 0` → `TRUE` (новый предмет, выставлен, ещё не продан);
   оба `0` → `FALSE` после 7 дней с первого появления или при неизвестной дате.
   В первые 7 дней успешный ответ `0/0` сохраняет прежний статус и обновляет счётчики и время проверки.
- **404** от API → валидный `FALSE` (`history_total = lots_total = 0`).
- **Транзиентная ошибка** (5xx/таймаут/сеть/неожиданный 429) → до 2 ретраев с backoff (2s, 5s);
  при неудаче сохраняются прежний статус и время проверки. Предмет со статусом `NULL` попадёт в следующий обычный прогон.

**Параметры задачи** (`audit_auction_status(force_recheck=False, stale_days=None, limit=None)`):
- без параметров — resumable-прогон `WHERE on_auction IS NULL` (без вердикта, в том числе свежие предметы с `0/0`);
- `force_recheck=True` — перепроверить ВСЕ предметы;
- `stale_days=N` — `on_auction IS NULL OR auction_checked_at < now() - N дней` (периодический ре-чек);
- `limit=N` — обработать не более N предметов (тестовый прогон).

**Устойчивость:** `bind=True, max_retries=0` (ретраи внутренние, на уровне одного предмета);
коммит после **каждого** предмета (рестарт воркера/деплой не теряет прогресс и не начинает заново).
Region — `settings.stalcraft_region` (`RU`), аукцион пер-региональный. Self-throttle
`AUDIT_REQUEST_DELAY = 1.5с` между предметами (~40 предметов/мин ≈ ~100 ед/мин лимитера,
25% от 400): Token Bucket жёстко гарантирует потолок, self-throttle не даёт бэкфиллу выесть резерв
непрерывного сбора. Прогресс логируется каждые 50 предметов. Прод-прогон: 1445 TRUE / 879 FALSE, errors=0.

**Admin-эндпоинты** (`app/api/v1/endpoints/admin.py`, `Depends(get_current_admin)`):

| Метод | URL | Описание |
|-------|-----|----------|
| POST | `/api/v1/admin/audit-auction-status` | Ставит задачу в очередь (`audit_auction_status.delay(...)`), тело `{force_recheck?, stale_days?, limit?}` опционально; отдаёт `{status: "queued", task_id}` |
| GET | `/api/v1/admin/audit-auction-status` | Прогресс из БД: `total`, `checked` (`on_auction` NOT NULL), `on_auction_true`, `on_auction_false`, `pending` (вердикт отсутствует), `last_checked_at` (включая успешные проверки без вердикта) |

Периодического beat НЕТ (по решению пользователя) — после `POST /items/refresh-catalog`
дёргать бэкфилл вручную для новых предметов (у них `on_auction IS NULL`).

---

## app/api/v1/endpoints/news.py — новости и анонсы

Файл: `backend/app/api/v1/endpoints/news.py`. Prefix `/news`, tags=["News"]. Подключён в `main.py` после `telegram_router`.

**Допустимые теги:** `обновление`, `тарифы`, `техработы`, `важно` (константа `ALLOWED_TAGS`, валидируется через `@validator` на входе). Поле `author_id` = `current_admin.id` при создании; SET NULL при удалении пользователя.

| Метод | URL | Auth | Описание |
|-------|-----|------|----------|
| GET | `/api/v1/news/` | user | Список опубликованных (`is_published=True`), `skip/limit=20`, ORDER BY `is_pinned DESC, created_at DESC` |
| GET | `/api/v1/news/{id}` | user | Одна новость (только published), 404 если нет |
| GET | `/api/v1/news/admin/all` | admin | Все новости включая черновики, `skip/limit=20` |
| POST | `/api/v1/news/` | admin | Создать, `author_id = current_admin.id` |
| PUT | `/api/v1/news/{id}` | admin | Частичное обновление (только переданные не-None поля) |
| DELETE | `/api/v1/news/{id}` | admin | Удалить, 404 если нет |

> `/api/v1/news/admin/all` объявлен до `/{id}` — FastAPI не трактует строку `"admin"` как `news_id`.

**Ответ (`NewsResponse`):** `id`, `author_id`, `author_username` (из `selectinload(News.author)`, `null` если автор удалён), `title`, `content`, `tags`, `is_pinned`, `is_published`, `created_at`, `updated_at`.

---

## app/services/analytics/market_radar.py — get_market_radar_aggregate

«Радар рынка» — кросс-юзерная агрегация `user_watchlist` (аддон `User.has_market_radar_addon`, не тариф, см. `docs/BUSINESS_LOGIC.md` §17). Эндпоинт `GET /market-radar/` (`backend/app/api/v1/endpoints/market_radar.py`), гейтится `Depends(get_market_radar_access)`.

**Входные данные:** только собственная БД — `user_watchlist`, `master_items`, `market_statistics`. Не делает новых обращений к Stalcraft API, не затрагивает rate limit.

**SQL-агрегация** (без новой Celery-задачи и без новой таблицы):
1. `SELECT item_id, quality_filter, enchant_filter, COUNT(DISTINCT user_id) AS watchers_count, COUNT(DISTINCT user_id) FILTER (WHERE created_at >= now() - interval '24 hours') AS new_watchers_24h FROM user_watchlist WHERE is_active=true GROUP BY item_id, quality_filter, enchant_filter LIMIT 500`. **Ревизия 2026-06-28:** `GROUP BY` дополнен `quality_filter, enchant_filter` (раньше — только `item_id`) — один `item_id` может занять несколько строк топа для разных комбинаций фильтров среди watcher'ов; `NULL`/`NULL` — отдельный бакет, PostgreSQL естественно разделяет его от заданных значений без доп. логики. **Ревизия 2026-06-29:** убран `ORDER BY watchers_count DESC` и `LIMIT 20` на этом запросе — `LIMIT` заменён на safety-cap `MAX_BUCKETS=500` (страховка от деградации при росте watchlist, не финальная сортировка). Реальная сортировка и обрезка на страницу — отдельный шаг после п.6, по `profitable_offers_count`.
2. JOIN `master_items` по `item_id` из топа — имя/иконка (`name_ru`, `name_en`, `icon_path`).
3. **Источник цены/объёма ветвится по бакету:**
   - `quality_filter IS NULL AND enchant_filter IS NULL` — JOIN глобальной `market_statistics` (`user_id IS NULL`) по `item_id` — `avg_price_24h`, `sales_volume_24h`, `demand_signals.bulk_spike`, `price_window="24h"`; `null`, если записи нет.
   - Бакет с хотя бы одним заданным фильтром — прямой запрос к `SalesHistory` (`price_per_unit`, `sale_time >= now() - 7d`, без фильтра по `region`) отфильтрованный через `_build_sales_filter(quality_filter, enchant_filter)` — функция перенесена из `backend/app/api/v1/endpoints/monitoring.py` в `backend/app/services/analytics/pricing.py` (общий сервисный модуль, чтобы services не импортировал из слоя api/endpoints; оба вызова в `monitoring.py` обновлены на импорт из нового места). Цена-ориентир = `statistics.median(prices)`, объём = `len(prices)`, `price_window="7d"`. Историческое покрытие qlt/ptn в `sales_history` было низким из-за бага парсинга `/history` (фикс 2026-06-29, см. `docs/NOTES.md`, `docs/BUSINESS_LOGIC.md`) — для старых записей без backfill `prices` всё ещё может быть пуст → оба поля `null` — ожидаемое поведение, строка не скрывается из топа.
   - `null` в обоих случаях — UI показывает «нет данных», предмет/бакет не скрывается из топа.
4. Сводка: `total_active_watchers` (`COUNT(*)` активных записей `user_watchlist`), `unique_items_tracked` (`COUNT(DISTINCT item_id)` активных).
5. Ответ API на каждый элемент `top_items` дополнен `quality_filter`, `enchant_filter`, `price_window` — фронт (`MarketRadarPage.tsx`) показывает чип качества/суффикс заточки и подпись окна цены под каждой строкой.
6. **`profitable_offers_count` (ревизия 2026-06-28, `_count_profitable_offers`):** на каждый бакет топа, если есть `avg_price` (п.3) — подзапрос `SELECT DISTINCT region FROM user_watchlist WHERE item_id=... AND is_active=true` (регионы по `item_id`, без фильтра quality/enchant — снэпшот лотов общий для всех бакетов одного `item_id`), затем на каждый найденный регион — последний глобальный снэпшот `SELECT * FROM collected_data WHERE item_id=... AND region=... AND user_id IS NULL ORDER BY collect_time DESC LIMIT 1`. `sell_options = make_sell_options(int(avg_price), sales_volume)` считается один раз на бакет (переиспользует уже посчитанные в п.3 значения, без повторного запроса). Каждый лот `raw_lots` снэпшота проверяется на `buyout>0`, `amount>0`, ликвидность (`_is_liquid`) и совпадение `quality_filter`/`enchant_filter` бакета (`_lot_quality_enchant`), затем `evaluate_lot_profit(risk="low", min_margin_pct=0.0)` — канонический порог без риск-надбавки (при `min_margin_pct=0.0` `risk` не влияет на результат математически, но передаётся явно, не как побочный эффект). Сумма выгодных лотов across регионов = `profitable_offers_count`; считается по уникальным физическим лотам снэпшота, не по watcher'ам — число не зависит от `watchers_count`. `None`, если `avg_price` бакета `None`. Не увеличивает TTL/не добавляет Celery-задачу — рост стоимости одного cache-miss (до ~60 доп. SQL-запросов снэпшотов на полный пересчёт топ-20, по индексу) признан некритичным при TTL=60с (см. `docs/tasks/market-radar.md`, ревизия 2, п.6).
   - **Перенос хелперов:** `_is_artefact`, `_lot_quality_enchant`, `_is_liquid` перенесены из `backend/app/services/profitable_lots.py` в `backend/app/services/analytics/pricing.py` (в дополнение к `_build_sales_filter`, перенесённой ревизией 1) — общий сервисный слой; `profitable_lots.py` импортирует их обратно.

Без минимального порога анонимности — в топ попадают предметы даже с 1 watcher'ом (Phase 1, осознанное решение).

7. **Сортировка и пагинация (ревизия 2026-06-29; ключ порядка изменён 2026-08-22):** после п.6 (метрики для всех бакетов до `MAX_BUCKETS=500`) — финальная сортировка по **`ev_offers_total DESC`** (`None` → `0`). `profitable_offers_count` остаётся в ответе как отображаемая метрика, но порядок страницы больше не задаёт; `watchers_count` не влияет на порядок с 2026-06-29.

8. **Ревизия 2026-08-22 — единый критерий выгодности** (ТЗ `docs/tasks/profitability-criteria-unification.md`, Этап 3; смена видимого порядка страницы подтверждена пользователем как продуктовое решение):
   - `_count_profitable_offers` зовёт `evaluate_lot_profit(..., tiers=TIER_ORDER)` — допуск по **любому** из трёх тиров, как в ленте (сигналы «Избранного» перешли на три тира тогда же, но **с 2026-08-24 сужены обратно до `fast`**; Радар этой правкой не затронут) — и возвращает **кортеж** `(profitable_offers_count, ev_offers_total)`. `ev_offers_total` = Σ `pricing.expected_value(scenarios)` по выгодным лотам бакета (сценарий тира лота берётся из `evaluated["profit"] × amount`, остальные — из цен `sell_options`; `ev = None` в сумму не идёт).
   - `_calculate_market_radar_aggregate` читает кривую дожития **один раз на пересчёт** (`load_survival(db, now)`) и передаёт её в `make_sell_options`: раньше Радар звал её без `survival`, поэтому `p_sold_6h` у опций не было вовсе. Пересчёт кэшируется 60 с, так что чтение таблицы дожития — раз в минуту.
   - **Замер на проде после фикса `9fc9953`: 228 бакетов, пересчёт агрегата 3.35 с, кэш `CACHE_TTL = 60` с.** Сравнить с прежним временем невозможно — до фикса агрегат падал целиком, поэтому критерий приёмки «прирост не более десятков миллисекунд» проверить не на чем.
   - **Фикс `9fc9953` (`AttributeError` на бакетах без фильтра):** волатильность для ветки `quality_filter IS NULL AND enchant_filter IS NULL` бралась как `stats.volatility_7d`, но у `market_statistics` колонка называется `price_volatility_7d` (`volatility_7d` есть у `artifact_variant_stats` и `feed_lots`). Ветка с фильтром считает волатильность из выборки продаж (`_volatility(prices)`) и потому не падала — дефект был ровно на бакетах `NULL/NULL`, то есть на самых массовых.

**Сигнатура и кэш:** `get_market_radar_aggregate(db: AsyncSession, page: int = 1, page_size: int = 20) -> dict`. Redis-кэш вынесен в общий `_get_cached_aggregate(db)` (ключ `market_radar:aggregate`, TTL 60 сек, не изменился) — кэшируется **весь** отсортированный список бакетов (не срез страницы), пагинация — `top_items[start:end]` в Python после чтения из кэша, без отдельного ключа на страницу и без `COUNT(*) OVER()` (метрика сортировки вычисляется в Python над JSON `raw_lots`, не SQL-колонка — пагинация на уровне SQL для неё невозможна). При недоступности Redis `_get_cached_aggregate` читает/пишет с `logger.warning` и просто пересчитывает на каждый запрос (без хард-фейла). Ответ дополнен `total_count` (длина полного списка), `page`, `page_size`. **Важно:** стоимость cache-miss (полный пересчёт `profitable_offers_count`) больше не зафиксирована на топ-20 — растёт линейно с числом бакетов до потолка `MAX_BUCKETS=500`. Замер на проде 2026-08-22: **228 бакетов, полный пересчёт 3.35 с** (прежняя оценка «~18 бакетов» устарела) — при TTL 60 с приемлемо, но запас до `MAX_BUCKETS` уже меньше половины: дальнейший рост watchlist потребует пересмотра TTL/safety-cap.

### get_watchlist_suggestions (обезличенные подсказки пустого «Избранного»)

`get_watchlist_suggestions(exclude_item_ids: set[str], limit: int = 6) -> list[dict]` (2026-07-24) — обслуживает `GET /watchlist/suggestions` (`backend/app/api/v1/endpoints/watchlist.py`). **Cache-read-only:** читает только готовый кэш через `_read_cached_aggregate()` и на промахе возвращает `[]` — тяжёлый пересчёт агрегата НЕ запускается (иначе негейтированный эндпоинт стал бы DoS-вектором для любого одобренного пользователя, security-ревью 2026-07-24; кэш греет только платный `/market-radar`). Дедуплицирует бакеты по `item_id` (max по `profitable_offers_count` и `watchers_count`), исключает `exclude_item_ids` и предметы без master-записи, ранжирует по кортежу `(has_profitable, _profit, _watchers)` убыв. (сначала выгодные сейчас, потом популярные) и обрезает до `limit`. **С 2026-08-22 `_profit` — это `ev_offers_total` бакета, а не `profitable_offers_count`** (дедуп по `item_id` берёт максимум по той же метрике): с допуском по трём тирам счётчик положителен почти у каждого бакета, и флаг перестал бы различать хоть что-то. Цена решения: бакет с выгодными лотами, но без измеренной вероятности продажи, флага не получит и уйдёт ранжироваться по популярности — тот же путь, что у случая «выгодных лотов сейчас нет». Отдаёт slim-DTO **без числовых счётчиков** — только `item_id`, `name_ru`, `name_en`, `icon_path` и два булевых флага `has_profitable` (`_profit > 0`) / `is_popular` (`_watchers >= SUGGEST_POPULAR_MIN_WATCHERS`, порог 2). Эндпоинт **НЕ гейтится** аддоном Радара (обезличенная выжимка ниже платного Радара). Формула и мотивация — `docs/BUSINESS_LOGIC.md` §«Радар рынка» (подраздел «Подсказки пустого Избранного»).

`_read_cached_aggregate() -> dict | None` — чистое чтение кэша `market_radar:aggregate` (без пересчёта); `None` = кэш пуст/недоступен. Используется `_get_cached_aggregate` и cache-read-only путём `get_watchlist_suggestions`.

`_get_cached_aggregate(db: AsyncSession) -> dict` — read-through helper Redis-кэша агрегата для платного Радара: `_read_cached_aggregate()`, при cache-miss вызывает `_calculate_market_radar_aggregate` и пишет обратно с TTL 60с. Прогрев кэша делает только этот (платный) путь — подсказки онбординга кэш не греют.

---

## Telegram-интеграция — текущая архитектура

**Приём команд — polling** (`app.run_polling()`); **доставка уведомлений — консьюмер
RabbitMQ** (с 2026-07-21, ранее был polling Redis каждые 15 сек). Оба живут в одном
процессе `telegram_bot`.

### Почему polling (команд), а не webhook

Хостинг-провайдер (`161.104.44.231`) блокирует исходящие TCP-соединения к диапазону Telegram Bot API (`149.154.x.x:443`). Webhook требует исходящего соединения для регистрации и для отправки сообщений. Polling работает, потому что использует long-polling GET к тем же IP, но через уже установленное соединение — видимо проходит в другой момент времени или через другой путь.

### Поток

```
telegram_bot (polling) ←→ api.telegram.org  (команды + уведомления)
backend (FastAPI)          → /api/v1/telegram/* (link-code, status, unlink)
```

**Сервис:** `telegram_bot` в обоих compose → `python /tg_bot/bot.py`; `depends_on rabbitmq healthy`. В проде ходит в RabbitMQ под `${RABBITMQ_USER}/${RABBITMQ_PASSWORD}` (не guest, харденинг как у `push_service`).  
**Код:** `telegram_bot/bot.py` — команды `/start /link /status /stop` + консьюмер уведомлений `_consume_loop` (событийный, слушает очередь `telegram.notifications`; ранее — polling-цикл `_notifier_loop` каждые 15 сек). `_consume_loop` обёрнут супервайзер-петлёй для авто-реконнекта.  
**Celery `scan_and_notify`:** **отключён** (дубль с рассылкой бота)

### Поток привязки аккаунта

1. Пользователь нажимает «Получить код» → `GET /api/v1/telegram/link-code` → 6-значный код в Redis (TTL 10 мин)
2. Отправляет боту: `/link 123456`
3. Бот (polling) читает команду, ищет код в Redis → сохраняет `telegram_chat_id` в таблицу `users`
4. `GET /api/v1/telegram/status` → `is_linked: true`

### Доставка уведомлений — консьюмер RabbitMQ (`_consume_loop`, с 2026-07-21)

Событийная (было: polling Redis каждые 15 сек). Бот объявляет и биндит собственную
durable-очередь `telegram.notifications` к DIRECT-exchange `push.events` по
routing_key `push` (`x-message-ttl=15 мин`) — брокер отдаёт копию каждого события,
которое публикует коллектор (fan-out параллельно `push.notifications` для web push).
Обработчики зеркалят `push_service`, но канал/гейт/дедуп — Telegram-специфичные.

| Параметр | Значение |
|----------|----------|
| Механизм | consumer `telegram.notifications` (best-effort `ack`, без DLX — не зациклить requeue на «ядовитом» событии) |
| Задержка | событийная (< 15 сек, заметно быстрее прежнего polling) |
| Dedup TTL | 48 ч (Redis ключ `tg_sent:{user_id}:{item_id}:{region}:{qlt}:{enchant}:{startTime}`, отдельно от `push_*_sent:*`) |
| Порог прибыли | `normal_net_price > buy_price` |
| Формат сообщения | все 3 опции с ✅/❌, явно "выставить X → получишь Y → прибыль Z" (рендер `build_lot_message` без изменений; `item_name` берётся из события, не из БД) |

### Уведомления о выбросе (`handle_emission`, bot.py)

С 2026-07-08 рассылку о старте/завершении выброса выполняет `telegram_bot`, а не Celery worker (worker через одноразовый `Bot(token)` терял отправки — Timed out / ConnectError). С 2026-07-21 срабатывает событийно на событие `emission` из очереди `telegram.notifications` (было: `notify_emission_events` в polling-цикле каждые 15 сек, выборка из БД по флагам).

- **Триггер:** событие `emission` (`phase=start|end`, несёт `event_id`) — fan-out всем привязанным без опроса БД.
- **Отсечка свежести:** `EMISSION_MAX_AGE_MIN = 15` мин — устаревшие события отбрасываются без рассылки (защита от спама историей после простоя бота/накопления в durable-очереди).
- **Получатели:** `telegram_chat_id IS NOT NULL` + `is_active` + `is_approved` + `UserSettings.notify_telegram` (нет строки настроек → считается True). Tier-гейт НЕ применяется — выброс глобальное событие, в отличие от премиум-сигналов по лотам.
- **Дедупликация через Redis** (с 2026-07-21): ключ `tg_emission_sent:{event_id}:{phase}` (зеркало `push_emission_sent:*`, отдельно от web push). Ранее — БД-флаги `emission_events.notified`/`end_notified`; теперь для Telegram они вестигиальны (продюсер их по-прежнему заполняет, см. `docs/DATABASE.md`).
- **Отправка:** живой `app.bot.send_message`, `parse_mode=HTML`, per-chat try/except; префикс `[STAGE]` при `IS_STAGE`.

### Уведомления Buy Sniper (`handle_buy_alert`, bot.py)

Раздел «Закупки // Buy Sniper» (2026-07-19). С 2026-07-21 срабатывает событийно на
событие `buy_alert` из очереди `telegram.notifications` (было: `notify_buy_alerts` в
polling-цикле каждые 15 сек с чтением `buymin:*`).

- **Триггер:** коллектор публикует `buy_alert` **только** при пересечении
  `price_per_unit ≤ BuyAlert.target_price` (`collectors.py`) — само условие
  срабатывания теперь проверяет продюсер; событие несёт `cheapest` + `target_price`.
- **Получатели:** `telegram_chat_id IS NOT NULL`, `is_active`, `UserSettings.notify_telegram`
  и тариф-гейт **`buy_sniper_notifications`** (только `advanced_plus`/`advanced_max`;
  на `advanced` раздел работает как ручной список целей без алертов) — это отдельный
  гейт от `telegram_notifications`, которым гейтятся уведомления о прибыльных лотах.
- **Сообщение:** «🛒 Дешёвый лот!» (`build_buy_message` из `event["cheapest"]` +
  `target_price`, рендер без изменений).
- **Дедупликация по лоту:** Redis-ключ `tg_buy_sent:{user}:{item}:{region}:{qlt}:{ench}:{start_time}`,
  TTL `NOTIF_DEDUP_TTL` (48ч) — один и тот же лот не спамит; новый более
  дешёвый лот (другой `start_time`) уведомит снова.

**Redis-ключи Buy Sniper:**

- `buymin:{user}:{item}:{region}:{qlt}:{ench}` — текущий самый дешёвый подходящий
  лот (JSON), TTL 300с, пишет коллектор в `_publish_signals`; читает только
  `GET /buy-sniper/` (бот с 2026-07-21 получает лот из события, не из этого ключа)
- `tg_buy_sent:{user}:{item}:{region}:{qlt}:{ench}:{start_time}` — дедуп отправки,
  TTL 48ч, пишет бот

---

## Web Push (push_service) — 2026-07-20

Второй канал уведомлений (браузерный web push) **параллельно** Telegram, с
минимальной задержкой через RabbitMQ. Полное ТЗ — `docs/tasks/web-push-notifications.md`.

```
collectors.py (_publish_signals / _collect_emission_async)
      │ publish {type, user_id, item, ...}
      ▼
RabbitMQ  exchange push.events (direct, key "push")  →  queue push.notifications
      ▼                                              └→  queue telegram.notifications (telegram_bot, с 2026-07-21)
push_service (consumer.py)  →  pywebpush + VAPID  →  FCM/Mozilla/Apple  →  Service Worker
```

Fan-out: DIRECT-exchange отдаёт копию каждого события обеим очередям (web push +
Telegram); каналы независимы (свой гейт, свой Redis-дедуп). См. раздел «Telegram».

**Сервис:** `push_service` в обоих compose → `python /push_service/consumer.py`
(переиспользует backend-образ, как `telegram_bot`). Async-консьюмер aio-pika,
prefetch 20, manual ack (без DLX — best-effort, всегда ack, нет бесконечного requeue).

**Типы событий и гейт по тарифу** (зеркалит Telegram):

| Событие | Тариф-гейт | Канальный тумблер |
|---|---|---|
| `profitable_lot` | `telegram_notifications` (advanced+) | `notify_browser_push` |
| `buy_alert` | `buy_sniper_notifications` (advanced_plus+) | `notify_browser_push` |
| `emission` (start/end) | без тарифа (как в боте) | `notify_browser_push` |

**Обработка:** грузит пользователя+настройки → гейт → грузит все
`push_subscriptions` (устройства) → рендерит компактный payload `{title, body, url, tag}`
→ шлёт на каждое устройство. На 404/410 подписка удаляется из БД (мёртвая).

**Дедуп (Redis, TTL 48ч, отдельно от `tg_*`):**
`push_sent:{user}:{item}:{region}:{qlt}:{ench}:{start_time}` (лоты),
`push_buy_sent:...:{start_time}` (закупки), `push_emission_sent:{event_id}:{phase}`
(выброс). Ключ ставится только при ≥1 успешной отправке.

**API (`backend/app/api/v1/endpoints/push.py`, prefix `/push`):**
`GET /vapid-public-key` (503 без ключей), `POST /subscribe` (upsert по endpoint, 204),
`POST /unsubscribe` (204). Таблица `push_subscriptions` — `docs/DATABASE.md`.

**Конфиг/секреты:** `RABBITMQ_URL`, `VAPID_PUBLIC_KEY`/`VAPID_PRIVATE_KEY`/`VAPID_SUBJECT`
(генерация и деплой — `docs/DEPLOY.md`).

**Telegram на той же очереди** (реализовано 2026-07-21): `telegram_bot` — второй
консьюмер `push.events` (очередь `telegram.notifications`). См. раздел «Telegram».

---

## Откат Telegram на polling-режим

Если webhook перестал работать (например, домен недоступен), можно быстро вернуть `bot.py` (polling):

**Шаг 1 — вернуть сервис в `docker-compose.prod.yml`:**

```yaml
  telegram_bot:
    build: ./backend
    env_file: .env
    environment:
      DATABASE_URL: postgresql+asyncpg://stalcraft:${POSTGRES_PASSWORD}@postgres:5432/stalcraft
      REDIS_URL: redis://redis:6379/0
    volumes:
      - ./telegram_bot:/tg_bot
    depends_on:
      postgres:
        condition: service_healthy
      redis:
        condition: service_healthy
    command: python /tg_bot/bot.py
    restart: unless-stopped
```

**Шаг 2 — убрать `TELEGRAM_WEBHOOK_URL` из `backend` environment** (или оставить пустым — `register_webhook()` пропустит регистрацию если URL пустой).

**Шаг 3 — деплой:**

```bash
docker-compose -f docker-compose.prod.yml up -d --build telegram_bot backend
```

`bot.py` использует **polling** — при старте автоматически снимает вебхук с Telegram.  
Уведомления в `bot.py` запускаются собственным asyncio-циклом (каждые 30 сек), независимо от Celery.  

> ⚠️ Polling и webhook нельзя использовать одновременно. При polling `TELEGRAM_WEBHOOK_URL` должен быть пустым, иначе при старте `backend` он снова зарегистрирует webhook и сломает polling.

---

## Правило обновления документации

При каждом изменении схемы БД:
1. Обновить `docs/DATABASE.md` (добавить поле в нужную таблицу)
2. Добавить строку в таблицу Миграции

При добавлении нового сервиса или Celery задачи:
1. Добавить раздел в `docs/SERVICES.md`
2. Если задача по расписанию — обновить таблицу расписания
