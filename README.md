# TidyAI

**Безпечний очищувач і оптимізатор ПК для Windows із порадами ШІ.**

TidyAI знаходить кеші, тимчасові файли та елементи автозавантаження, за бажанням
запитує другу думку в мовної моделі, а потім **перевіряє кожну пропозицію
детермінованим шаром безпеки** і показує, що саме відбудеться. Модель лише
радить — вона ніколи нічого не виконує.

![Панель](docs/screenshots/dashboard.png)

## Можливості

| Розділ | Що вміє |
|---|---|
| Панель | оцінка здоров’я 0–100, обладнання, живі графіки ЦП / ОЗП / дисків |
| Очищення | кеші Windows, браузерів і програм, великі старі файли, дублікати, порожні теки; вибір кожного елемента, попередній перегляд, Кошик |
| Оптимізація | режими «Продуктивність / Баланс / Якість», автозавантаження та схеми живлення зі скасуванням |
| ШІ-помічник | відповіді лише текстом на основі анонімізованого підсумку |
| Історія | зміни зі скасуванням, журнал аудиту, звіти Markdown і PDF |
| Налаштування | Mock / Gemini / OpenAI-сумісні / Anthropic, приватність, тема, мова (UA/EN) |

| Очищення | Оптимізація |
|---|---|
| ![Очищення](docs/screenshots/cleaner.png) | ![Оптимізація](docs/screenshots/optimizer.png) |

## Встановлення та запуск

Потрібні Windows 10/11 і Python 3.12 або новіший.

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\Activate.ps1
```

```powershell
pip install -e ".[dev]"
```

```powershell
python -m tidyai
```

Типовий провайдер — **Mock**: повністю офлайн, ключ не потрібен. Ключі реальних
провайдерів зберігаються в Диспетчері облікових даних Windows. Локальні моделі
(Ollama, LM Studio) працюють через «OpenAI-сумісний» провайдер з адресою
`http://localhost:11434/v1` без ключа.

Спробувати на вигаданих даних, нічого не змінюючи на ПК:

```powershell
python scripts/seed_demo_data.py
```

## Збірка `TidyAI.exe`

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
```

Результат — `dist\TidyAI.exe`.

## Перевірка якості

```powershell
ruff check .
```

```powershell
ruff format --check .
```

```powershell
mypy
```

```powershell
pytest --cov
```

Скриншоти для курсової перегенеровуються так:

```powershell
python scripts/make_screenshots.py
```

## Документація

- [Архітектура](docs/ARCHITECTURE.md)
- [Модель безпеки та загрози](docs/SAFETY.md)
- [Посібник користувача](docs/USER_GUIDE.md)
- [Оцінка здоров’я](docs/HEALTH.md)
- [Проєктні рішення](docs/DECISIONS.md)

## Ліцензія

MIT — див. [LICENSE](LICENSE).
