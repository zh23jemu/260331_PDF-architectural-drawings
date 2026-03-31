# PDF Wall Detector

Use the project virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Run the detector:

```powershell
.\.venv\Scripts\python.exe .\wall_detector.py --input .\1.pdf --output-pdf .\annotated_walls.pdf --output-json .\walls.json
```

The script targets vector PDFs exported from tools like Revit and paints:

- earthy yellow: wall between two units
- pink: wall between a unit and internal public space

It does not attempt to color exterior facade walls.
