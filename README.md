# CEP Coverage Map — Quick Instructions

## 1. Add a new base

```powershell
cd to file
python scripts/add_ceps.py
```

Enter:
1. Base name
2. Base location CEP
3. Paste delivery CEP list
4. Press `Ctrl + Z`, then `Enter` to finish.
5. Paste delivery CEP frequency list
6. Press `Ctrl + Z`, then `Enter` to finish.

## 2. Generate the map

```powershell
python scripts/generate_map.py
```

Wait until generation finishes successfully.

## 3. Open the map

```powershell
python -m http.server 8000
```

Open in your browser:

http://localhost:8000

```