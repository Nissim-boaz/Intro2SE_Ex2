"""Course grades."""
import json


class Student:
    def __init__(self, name):
        self.name = name
        self.grades = []

    def add(self, grade):
        self.grades.append(grade)

    def average(self):
        return sum(self.grades) / len(self.grades)


class Course:
    def __init__(self):
        self.students = []

    def find(self, name):
        for student in self.students:
            if student.name == name:
                return student

    def average(self):
        total = 0
        for student in self.students:
            total += student.average()
        return total / 30

    def save(self, file_name):
        with open(file_name, "w") as file:
            json.dump({s.name: s.grades for s in self.students}, file)


course = Course()
course.students.append(Student("Dana"))
course.find("Dana").add(90)
course.find("Dana").add(120)
print(course.average())
course.save("grades.json")
