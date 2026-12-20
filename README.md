# מכירים את הארץ?

משחק דפדפן להכרת הארץ על גבי תצלום לוויין: מקבלים שם ודוקרים על המפה, או מקבלים נקודה ומקלידים את השם.

**לשחק:** https://dvir-drori.github.io/israel-geo-game/

## מבנה

- `index.html`: המשחק כולו, קובץ אחד עם Leaflet.
- `data/places.json`: יישובים, נחלים ומקומות עניין. נוצר אוטומטית, לא עורכים ידנית.
- `scripts/build_places.py`: בונה את קובץ הנתונים. ספריית התקן של Python בלבד.
- `.github/workflows/update-data.yml`: מריץ את הסקריפט פעם בחודש, או ידנית מלשונית Actions.

להרצה מקומית צריך שרת, כי הדפדפן לא טוען קובצי נתונים מ-`file://`:

```
python -m http.server 8000
```

## מקורות ורישיונות

- מקומות: © תורמי [OpenStreetMap](https://www.openstreetmap.org/copyright), ברישיון ODbL. `data/places.json` הוא מסד נתונים נגזר ולכן גם הוא ב-ODbL.
- השלמת אוכלוסייה: [קובץ היישובים של הלמ"ס](https://data.gov.il/dataset/localities-in-israel).
- תצלום לוויין: [Sentinel-2 cloudless 2024](https://s2maps.eu) by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2024), לשימוש לא מסחרי (CC BY-NC-SA 4.0).
