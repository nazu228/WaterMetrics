# Инструкция разработчика: WaterMetrics на новом компьютере

Репозиторий: **https://github.com/nazu228/WaterMetrics**

Инструкция рассчитана на Windows 10/11 и PowerShell. Все команды можно копировать целиком.

---

## 1. Что где хранится

| Что | Где |
|---|---|
| Исходный код, история версий | GitHub: `nazu228/WaterMetrics`, ветка `main` |
| Готовые версии программы | GitHub Releases: https://github.com/nazu228/WaterMetrics/releases |
| Установленная программа | `C:\Users\<USERNAME>\AppData\Local\Programs\WaterMetrics` |
| Настройки, история, локальные версии | `C:\Users\<USERNAME>\.watermetrics` |
| Сборка exe/установщика | GitHub Actions, вручную собирать не обязательно |

Важно: GitHub хранит **код и релизы**, но не настройки конкретного компьютера. Файлы из `%USERPROFILE%\.watermetrics` (нормативы, история файлов, выбранная тема) на другом ПК свои. При необходимости их можно перенести вручную.

---

## 2. Установка инструментов на новом ПК

Открой PowerShell и выполни:

```powershell
winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements
winget install --id GitHub.cli -e --source winget --accept-package-agreements --accept-source-agreements
winget install --id Python.Python.3.11 -e --source winget --accept-package-agreements --accept-source-agreements
```

Опционально:

```powershell
# Редактор кода
winget install --id Microsoft.VisualStudioCode -e --source winget --accept-package-agreements --accept-source-agreements

# Нужен только для локальной сборки установщика. CI собирает установщик сам.
winget install --id JRSoftware.InnoSetup -e --source winget --accept-package-agreements --accept-source-agreements
```

После установки **закрой и снова открой PowerShell**, чтобы обновился `PATH`. Проверка:

```powershell
git --version
gh --version
python --version
```

Рекомендуется Python 3.11 — именно на нём собирает GitHub Actions. Python 3.15 тоже работает, но 3.11 даёт максимальное совпадение с CI.

---

## 3. Первичная настройка GitHub

### 3.1. Вход в GitHub CLI

```powershell
gh auth login
```

Отвечай так:

1. `GitHub.com`
2. `HTTPS`
3. `Login with a web browser`
4. Скопируй одноразовый код, открой браузер и подтверди вход.

Проверка:

```powershell
gh auth status
```

Должно быть написано `Logged in to github.com account nazu228`.

Настрой Git, чтобы GitHub CLI сам подставлял доступ:

```powershell
gh auth setup-git
```

### 3.2. Подпись коммитов

```powershell
git config --global user.name "nazu228"
git config --global user.email "nazu228@users.noreply.github.com"
git config --global init.defaultBranch main
```

При желании включи нормализацию переводов строк для Windows:

```powershell
git config --global core.autocrlf true
```

---

## 4. Клонирование проекта и первый запуск

```powershell
New-Item -ItemType Directory -Force "$HOME\projects" | Out-Null
Set-Location "$HOME\projects"
gh repo clone nazu228/WaterMetrics
Set-Location WaterMetrics
```

Создай виртуальное окружение и установи зависимости:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Если PowerShell запрещает активацию окружения:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
.\.venv\Scripts\Activate.ps1
```

Запуск программы из исходников:

```powershell
python main.py
```

Проверка синтаксиса без запуска:

```powershell
python -m compileall -q config.py main.py models.py core services ui
```

---

## 5. Ежедневный рабочий цикл

### 5.1. Начало работы

Всегда забирай свежие изменения перед началом:

```powershell
git pull --ff-only
git status
```

Если `git status` пишет `working tree clean` — можно работать.

### 5.2. Изменения и проверка

После правок:

```powershell
git status
git diff
python -m compileall -q config.py main.py models.py core services ui
python main.py
```

Проверь, что в изменения не попали лишние файлы: `.env`, ключи, `build/`, `dist/`, `.venv/`, пользовательские Excel-файлы.

### 5.3. Коммит и отправка

```powershell
git add FILE1.py FILE2.py
git commit -m "fix(ui): исправлено поведение панели"
git push
```

Формат сообщения коммита:

```text
type(scope): краткое описание
```

Типы: `feat`, `fix`, `docs`, `chore`, `refactor`, `test`.

Примеры:

```text
feat(dashboard): добавлен новый виджет
fix(updater): исправлена проверка версии
docs(readme): обновлена инструкция
chore(release): версия 1.4.2
```

### 5.4. Работа через отдельную ветку (для рискованных изменений)

```powershell
git switch -c fix-scroll-state
# ... правки ...
git add FILE1.py FILE2.py
git commit -m "fix(ui): исправлено состояние скролла"
git push -u origin fix-scroll-state
gh pr create --fill
gh pr merge --squash --delete-branch
```

Для небольших правок можно работать прямо в `main`, но ветка + PR безопаснее: основной код не ломается до проверки.

---

## 6. Выпуск новой версии

Релиз создаётся автоматически по тегу. Вручную создавать Release на сайте GitHub не нужно.

### 6.1. Поднять версию

Версия должна совпадать в нескольких местах. Пример для `1.4.2`:

1. `config.py`:

```python
APP_VERSION: str = "1.4.2"
```

2. `main.py` — два значения по умолчанию:

```python
active_ver = "1.4.2"
...
active_ver = settings.value("ActiveVersion", "1.4.2", type=str).lstrip("vV")
```

3. `installer/setup_script.iss` — три места:

```text
; Inno Setup Script for WaterMetrics Professional Edition v1.4.2
#define MyAppVersion "1.4.2"
OutputBaseFilename=WaterMetrics_Setup_v1.4.2
```

4. `test_updater_and_onboarding.py` — тест версии:

```python
def test_app_version_is_1_4_2(self):
    self.assertEqual(APP_VERSION, "1.4.2")
```

5. `CHANGELOG.md` — добавь новую секцию сверху:

```markdown
## 🚀 [v1.4.2] — 2026-12-01

### Кратко
- Что изменилось.
```

Проверь, что в коде и установщике не осталось старой версии (в `CHANGELOG.md` старые версии остаются как история):

```powershell
git grep -n "1\.4\.1" -- config.py main.py installer/setup_script.iss test_updater_and_onboarding.py
```

### 6.2. Коммит, тег, релиз

```powershell
python -m compileall -q config.py main.py models.py core services ui
git add config.py main.py installer/setup_script.iss test_updater_and_onboarding.py CHANGELOG.md
git commit -m "chore(release): версия 1.4.2"
git push origin main

git tag -a v1.4.2 -m "WaterMetrics v1.4.2"
git push origin v1.4.2
```

Именно push тега запускает сборку. Обычный push в `main` релиз не создаёт.

### 6.3. Проверка сборки

```powershell
gh run list -L 3
gh run watch RUN_ID --exit-status
gh release view v1.4.2
```

`RUN_ID` — номер запуска из первой колонки `gh run list` (например, `46439040698`).

GitHub Actions автоматически:

1. Ставит Python 3.11 и зависимости.
2. Собирает `WaterMetrics.exe` через PyInstaller.
3. Собирает установщик Inno Setup.
4. Собирает компактный `patch.zip` с исходниками.
5. Создаёт Release и прикрепляет три файла.

Ожидаемые файлы релиза:

```text
WaterMetrics.exe
WaterMetrics_Setup_v1.4.2.exe
WaterMetrics_v1.4.2_patch.zip
```

### 6.4. Если сборка упала

Посмотреть ошибку:

```powershell
gh run view RUN_ID --log-failed
```

Если релиз/тег уже создан и нужно перевыпустить:

```powershell
gh release delete v1.4.2 --yes
git tag -d v1.4.2
git push origin :refs/tags/v1.4.2
# исправь код, закоммить, затем снова:
git tag -a v1.4.2 -m "WaterMetrics v1.4.2"
git push origin v1.4.2
```

---

## 7. Как программа получает обновления

Начиная с **v1.4.1** используется только GitHub:

- `services/updater_service.py` запрашивает `https://api.github.com/repos/nazu228/WaterMetrics/releases/latest`.
- Яндекс-бакет и `version.json` больше не используются.
- Если приложение запущено как `.exe`, оно сначала выбирает `WaterMetrics_Setup_*.exe`, затем `WaterMetrics.exe`, затем `.zip`.
- Если приложение запущено из исходников, выбирается `*patch.zip`.
- Новая версия появляется у пользователей только после создания **обычного (не draft и не prerelease) релиза** с тегом `vX.Y.Z`.

Важно: тег и версия в `config.py` должны совпадать. Если тег `v1.4.2`, а в коде `1.4.1`, приложение будет считать, что обновления нет.

---

## 8. Установка программы на другом ПК (без разработки)

1. Открой https://github.com/nazu228/WaterMetrics/releases/latest
2. Скачай `WaterMetrics_Setup_vX.Y.Z.exe`.
3. Запусти установщик.
4. Дальше программа сама проверяет обновления на GitHub.

Пользовательские данные лежат в `%USERPROFILE%\.watermetrics`. Чтобы перенести настройки на другой ПК:

```powershell
# на старом ПК
Copy-Item "$HOME\.watermetrics\settings.json" "$HOME\Desktop\watermetrics-settings.json"
```

На новом ПК положи файл обратно в `%USERPROFILE%\.watermetrics\settings.json`. Файл `history.json` содержит сетевые пути и нужен только при желании сохранить историю.

Не копируй папку `versions` между компьютерами без необходимости: актуальная версия приходит из GitHub Releases.

---

## 9. Частые проблемы

| Проблема | Решение |
|---|---|
| `gh: не распознано имя` | Закрой и открой PowerShell заново, проверь `PATH` |
| `gh auth status` показывает не тот аккаунт | `gh auth logout`, затем `gh auth login` |
| `git push` отклонён | `git pull --rebase origin main`, разреши конфликты, `git push` |
| Тег уже существует | Удали локальный и удалённый тег, создай заново |
| Релиз не появился | Проверь, что запушен тег `vX.Y.Z`, а не только `main` |
| CI упал на PyInstaller | `gh run view RUN_ID --log-failed`; проверь импорты и `requirements.txt` |
| Inno Setup не найден локально | Это не ошибка: установщик собирает CI |
| PowerShell не активирует venv | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| GitHub API отвечает 403 | Проверь `gh auth status`; авторизованные запросы имеют больший лимит |
| В коммит попали лишние файлы | `git reset`, затем `git add` только нужных файлов |

---

## 10. Шпаргалка

```powershell
# состояние
git status
git log --oneline -10
git diff

# синхронизация
git pull --ff-only
git push

# ветка
git switch -c my-fix
git push -u origin my-fix
gh pr create --fill
gh pr merge --squash --delete-branch

# релиз
git tag -a v1.4.2 -m "WaterMetrics v1.4.2"
git push origin v1.4.2
gh run list -L 3
gh release view v1.4.2

# GitHub CLI
gh auth status
gh repo view --web
gh release list
```

---

## 11. Безопасность

- Репозиторий **публичный**. Не коммить ключи, пароли, `.env`, персональные данные и рабочие Excel-файлы.
- `.gitignore` уже исключает `.env`, `.watermetrics`, `build/`, `dist/`, `.venv/` и часть пользовательских xlsx.
- Перед коммитом всегда смотри `git status` и `git diff`.
- На чужом компьютере после работы выполни `gh auth logout` и удали папку проекта.
- Если ключ или токен всё же попал в коммит — сразу отзови его в GitHub/Yandex Cloud и очисти историю, простого удаления файла недостаточно.

---

## 12. Полезные ссылки

- Репозиторий: https://github.com/nazu228/WaterMetrics
- Релизы: https://github.com/nazu228/WaterMetrics/releases
- GitHub Actions: https://github.com/nazu228/WaterMetrics/actions
- GitHub CLI: https://cli.github.com/manual/
- Git: https://git-scm.com/doc
