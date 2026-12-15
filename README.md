# FreshKeep — Smart Food Expiry Tracker

## Setup on Windows PowerShell

```powershell
cd $HOME\Desktop\smart_food_expiry_tracker
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000 and register an account.

## OCR requirement
`pytesseract` is a Python wrapper. The Tesseract OCR engine must also be installed separately on Windows. After installing Tesseract, if it is not on PATH, add this to `ocr.py` after imports:

```python
import pytesseract
pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
```

Restart Flask. If OCR is unavailable, dates can still be entered manually.

## Notes
- OCR output is a suggestion and must be verified.
- Each purchase is a separate pantry record, even if the product name is identical.
- Printed expiry takes priority; otherwise Best Before duration is calculated from MFG; otherwise the manual final date is used.
- For Android PWA installation, deploy over HTTPS. The phone camera requires a secure context (HTTPS or localhost).
- This is a development starter. Set a private SECRET_KEY before deployment.
