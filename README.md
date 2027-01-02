# Medusium

Репозиторий системных пакетов для Arch Linux / CachyOS (x86_64).

| Пакет | Исходники |
|---|---|
| `bundle` | Метапакет Bundle: CLI, portal, manager |
| `bundle-cli`, `bundle-portal`, `bundle-manager`, `bundle-runtime` | [fakelog/Bundle](https://github.com/fakelog/Bundle) |
| `lawn-desktop` | Метапакет: compositor, dock, panel, launcher, settings (без собственных исполняемых файлов) |
| `compositor` (совместимость с `lawn-compositor`) | [os-medusa/lawn-compositor](https://github.com/os-medusa/lawn-compositor) |
| `lawn-dock` | [os-medusa/lawn-dock](https://github.com/os-medusa/lawn-dock) |
| `lawn-launcher` | [os-medusa/lawn-launcher](https://github.com/os-medusa/lawn-launcher) |
| `lawn-panel` | [os-medusa/lawn-panel](https://github.com/os-medusa/lawn-panel) |
| `lawn-settings` | [os-medusa/lawn-settings](https://github.com/os-medusa/lawn-settings) |
| `lawn-shell` (экспериментальный, отдельная установка) | [os-medusa/lawn-shell](https://github.com/os-medusa/lawn-shell) |
| `lawn-auth` (экспериментальный, отдельная установка) | [os-medusa/lawn-auth](https://github.com/os-medusa/lawn-auth) |
| `lawn-calculator` | [os-medusa/calculator](https://github.com/os-medusa/calculator) |

## Сборка и публикация

Один workflow, как в [Cutefish](https://github.com/repo-medusa/cutefish): [Build and publish Medusium](https://github.com/repo-medusa/medusium/actions/workflows/build-packages.yml).

Запускается после push в main, по расписанию и вручную через **Run workflow**. Дополнительные параметры не требуются. Этапы: `resolve` → `prepare` → `build` → `sign` → `deploy`.

Один запуск обновляет исходные ревизии всех компонентов, последовательно собирает изменившиеся пакеты и публикует одну подписанную базу. Неизменившиеся пакеты переиспользуются; при сбое сборки сохраняется предыдущий подписанный пакет, а остальные компоненты продолжают собираться.

Рецепты располагаются в отдельных директориях `packaging/<package>`. Исходные ревизии и версии Lawn синхронизируются из main. Toolkit и Framework компилируются в составе приложений Rust, не отдельными runtime-пакетами; пустой lawn-core пока не имеет пакета. До компиляции выполняется одно разрешение зависимостей: Cargo.lock берётся из точного исходного дерева или генерируется для него. Фактический lock, его SHA256 и ревизии исходников сохраняются в артефактах и подписанном provenance. Для Shell проверяется также отдельный lock нативного GPUI overlay. Сборка фиксирует текущий коммит main при подготовке и выполняется через `makepkg --nocheck`, без ожидания тестового CI и без запуска дополнительных тестов. Новые коммиты не отменяют уже выбранный снимок. Существующие подписанные пакеты сохраняются, новые подписываются перед публикацией GitHub Pages.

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

Bundle устанавливается отдельно: `sudo pacman -S medusium/bundle`. Метапакет не содержит бинарников и зависит от `bundle-cli`, `bundle-portal` и `bundle-manager` одной версии. Отдельный статический `bundle-runtime` нужен только при создании переносимых пакетов; его можно установить дополнительно. В готовом `.bundle` он уже встроен. При каждой сборке выбирается текущий upstream main и фиксируется один SHA для всего набора. Все пять пакетов публикуются вместе или сохраняется прежняя подписанная версия; смешивать релизы нельзя. Установка не переключает сеанс и не назначает доверие издателям.

Метапакет `lawn-desktop` устанавливает пять текущих пакетов сеанса и не подменяет их бинарники. Дополнительные `lawn-shell` и `lawn-auth` собираются отдельно и не активируют сеанс, экран входа или блокировки автоматически. Пока их штатная интеграция в compositor не готова, используйте существующие Dock, Panel, Launcher и нативный Login/Lock. Наличие экспериментального пакета не означает готовность новой оболочки. Lawn Calculator устанавливается отдельно под приложением `ru.medusium.lawn.Calculator`; предыдущий Cutefish Bundle не заменяется.

Пакеты Lawn остаются в разработке; наличие в репозитории не обещает полную аппаратную совместимость. Обычный сеанс Lawn использует GLES; Vulkan доступен отдельным экспериментальным сеансом.

Для сопровождающих: GitHub Pages использует Actions, приватный ключ находится только в environment `signing` (`MEDUSA_SIGNING_KEY`). Не помещайте ключ в Git. Исходники и версии компонентов фиксируются в автоматически обновляемом `ci/promotion-plan.json`; метапакет `lawn-desktop` версионируется собственным PKGBUILD, а его происхождение фиксируется Git blob SHA этого рецепта. Публикуется актуальная версия каждого пакета, как в Cutefish.
