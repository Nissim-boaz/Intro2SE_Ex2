"""The menu of the gradebook."""
from pathlib import Path

from gradebook import Gradebook

FILE = Path("grades.json")
MENU = "1. הוספת ציון\n2. ממוצע של סטודנט\n3. ממוצע הקורס\n4. שמירה ויציאה\n> "


def add_grade(book: Gradebook) -> None:
    """Ask for a name and a grade, and explain what is wrong if they aren't valid."""
    name = input("שם: ")
    try:
        book.add_grade(name, float(input("ציון: ")))
    except ValueError as problem:
        print(f"הציון לא נוסף: {problem}")


def show_average(book: Gradebook) -> None:
    """Print the average of one student."""
    name = input("שם: ").strip()
    if name in book.grades:
        print(f"הממוצע של {name}: {book.average(name):.1f}")
    else:
        print("אין סטודנט בשם הזה")


def main() -> None:
    """Show the menu until the user leaves, and save on the way out."""
    book = Gradebook.load(FILE)
    while (choice := input(MENU).strip()) != "4":
        if choice == "1":
            add_grade(book)
        elif choice == "2":
            show_average(book)
        elif choice == "3":
            average = book.course_average()
            print("אין עדיין ציונים" if average is None else f"ממוצע הקורס: {average:.1f}")
        else:
            print("אין אפשרות כזו")
    book.save(FILE)


if __name__ == "__main__":
    main()
