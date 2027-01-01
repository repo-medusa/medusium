# Medusium

Репозиторий системных пакетов для Arch Linux / CachyOS (x86_64).

| Пакет | Исходники |
|---|---|
| `bundle-portal` | [fakelog/Bundle](https://github.com/fakelog/Bundle) |
| `lawn-desktop` | Метапакет: compositor, dock, panel, launcher, settings (без собственных исполняемых файлов) |
| `lawn-compositor` | [os-medusa/lawn-compositor](https://github.com/os-medusa/lawn-compositor) |
| `lawn-dock` | [os-medusa/lawn-dock](https://github.com/os-medusa/lawn-dock) |
| `lawn-launcher` | [os-medusa/lawn-launcher](https://github.com/os-medusa/lawn-launcher) |
| `lawn-panel` | [os-medusa/lawn-panel](https://github.com/os-medusa/lawn-panel) |
| `lawn-settings` | [os-medusa/lawn-settings](https://github.com/os-medusa/lawn-settings) |

## Сборка и публикация

Один workflow, как в [Cutefish](https://github.com/repo-medusa/cutefish): [Build and publish Medusium](https://github.com/repo-medusa/medusium/actions/workflows/build-packages.yml).

Запускается после push в main, по расписанию и вручную через **Run workflow**. Дополнительные параметры не требуются. Этапы: `prepare` → `build` → `sign` → `deploy`.

Один запуск обновляет исходные ревизии всех компонентов, последовательно собирает изменившиеся пакеты и публикует одну подписанную базу. Неизменившиеся пакеты переиспользуются; при сбое сборки сохраняется предыдущий подписанный пакет, а остальные компоненты продолжают собираться.

Рецепты располагаются в отдельных директориях `packaging/<package>`. Исходные ревизии и версии Lawn синхронизируются из main. Toolkit и Framework являются закреплёнными зависимостями Rust, не отдельными runtime-пакетами. Сборка фиксирует текущий коммит main при подготовке и выполняется через `makepkg --nocheck`, без ожидания тестового CI и без запуска дополнительных тестов. Новые коммиты не отменяют уже выбранный снимок. Существующие подписанные пакеты сохраняются, новые подписываются перед публикацией GitHub Pages.

## Установка

Подключение репозитория:

```bash
curl -fsSL https://repo-medusa.github.io/medusium/install.sh | sudo bash
```

Обновление и установка доступных пакетов:

```bash
sudo pacman -Syu
sudo pacman -S lawn-desktop
```

Метапакет `lawn-desktop` устанавливает пять текущих пакетов сеанса и не подменяет их бинарники. Имя `lawn-shell` зарезервировано для [единого исполняемого Shell](https://github.com/os-medusa/lawn-shell), который пока не запускает рабочий сеанс. Его и Lawn Auth можно включить после квалификации интеграции; до этого используются существующие Dock, Panel и Launcher.

Пакеты Lawn остаются в разработке; наличие в репозитории не обещает полную аппаратную совместимость. Обычный сеанс Lawn использует GLES; Vulkan доступен отдельным экспериментальным сеансом.

Для сопровождающих: GitHub Pages использует Actions, приватный ключ находится только в environment `signing` (`MEDUSA_SIGNING_KEY`). Не помещайте ключ в Git. Исходники и версии компонентов фиксируются в автоматически обновляемом `ci/promotion-plan.json`; метапакет `lawn-desktop` версионируется собственным PKGBUILD, а его происхождение фиксируется Git blob SHA этого рецепта. Публикуется актуальная версия каждого пакета, как в Cutefish.
