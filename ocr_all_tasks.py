import pytesseract
pytesseract.pytesseract.tesseract_cmd = '/opt/homebrew/bin/tesseract'
import asyncio
import sqlite3
import pytesseract
from PIL import Image
from pdf2image import convert_from_path
from create_bot import bot
from db import DB

async def ocr_task(file_id, task_id):
    file = await bot.get_file(file_id)
    file_path = file.file_path
    temp_path = f"temp_{task_id}"
    await bot.download_file(file_path, temp_path)

    if file_path.endswith('.pdf'):
        images = convert_from_path(temp_path, dpi=200)
        text = "\n".join(
            pytesseract.image_to_string(img, lang="rus+eng")
            for img in images
        )
    else:
        img = Image.open(temp_path)
        text = pytesseract.image_to_string(img, lang="rus+eng")

    return text

async def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, task_file_id FROM tasks "
        "WHERE task_file_id IS NOT NULL AND task_file_id != '' "
        "AND (task_text_ocr IS NULL OR task_text_ocr = '')"
    )
    tasks = cursor.fetchall()
    conn.close()

    for task in tasks:
        print(f"OCR задачи {task['id']}...")
        try:
            text = await ocr_task(task['task_file_id'], task['id'])
            conn = sqlite3.connect(DB)
            conn.execute(
                "UPDATE tasks SET task_text_ocr = ? WHERE id = ?",
                (text, task['id'])
            )
            conn.commit()
            conn.close()
            print(f"  Готово, {len(text)} символов")
        except Exception as e:
            print(f"  Ошибка: {e}")

if __name__ == "__main__":
    asyncio.run(main())