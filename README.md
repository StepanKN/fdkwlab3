# Лабораторная 3 — конвертер валют

Спецификации подготовлены через GitHub Spec Kit с интеграцией Codex. Реализацию по проектным артефактам выполняет Google Antigravity.

- [Конституция](.specify/memory/constitution.md)
- [Спецификация](specs/001-currency-converter/spec.md)
- [План](specs/001-currency-converter/plan.md)
- [Задачи](specs/001-currency-converter/tasks.md)

После слияния спецификаций через Pull Request создайте ветку `lab3-implementation` от обновлённой `main`. Откройте репозиторий в Antigravity и передайте агенту ссылки на четыре файла выше. Попросите выполнить T01–T07 и записать наблюдения после первой попытки. После слияния реализации создайте `lab3-tests`, выполните T08–T12 и откройте отдельный Pull Request.

## Требования и подготовка окружения (Windows)

- **Python**: 3.10 или выше.
- **Tkinter**: входит в стандартный установщик Python для Windows (убедитесь, что при установке отмечен компонент `tcl/tk and IDLE`). Проверить наличие можно командой:
  ```powershell
  python -m tkinter
  ```
- **База часовых поясов для Windows (`tzdata`)**: на Windows системная база IANA может отсутствовать в стандартной поставке Python, поэтому для корректного определения текущей даты в `Europe/Chisinau` установите пакет `tzdata`:
  ```powershell
  python -m pip install tzdata
  ```

## Запуск приложения

Из корня репозитория выполните:

```powershell
python -m converter.app
```

## Запуск unit-тестов

Из корня репозитория выполните `python -m unittest discover -s tests -v`. Тесты используют локальные XML-образцы и подменяют сетевые запросы.
