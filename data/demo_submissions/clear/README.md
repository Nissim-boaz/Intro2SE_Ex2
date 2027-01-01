# יומן ציונים

תוכנית קטנה שמנהלת את הציונים של קורס אחד.

## הרצה

```
python main.py
python -m unittest
```

אין צורך להתקין שום דבר מעבר ל-Python 3.10.

## המבנה

- `gradebook.py`: המחלקה `Gradebook`, עם כל החישובים והשמירה לקובץ.
- `main.py`: התפריט. הוא רק קורא קלט ומדפיס, ולא מחשב שום דבר.
- `test_gradebook.py`: הבדיקות.

```mermaid
classDiagram
  class Gradebook {
    +add_grade(student, grade)
    +average(student) float
    +course_average() float
    +save(path)
    +load(path) Gradebook
  }
  main ..> Gradebook
```

## החלטות

- ציון שהוא לא מספר בין 0 ל-100 נדחה עם `ValueError`, וה-`main` מציג למשתמש מה לתקן.
- ממוצע הקורס הוא הממוצע של ממוצעי הסטודנטים, כדי שסטודנט עם הרבה ציונים לא ישפיע יותר מאחרים.
