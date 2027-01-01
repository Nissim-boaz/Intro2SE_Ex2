import json
import os


def run():
    d = {}
    if os.path.exists("data.json"):
        f = open("data.json", encoding="utf-8")
        d = json.load(f)
        f.close()
    while True:
        print("1 - add student")
        print("2 - add grade")
        print("3 - student average")
        print("4 - course average")
        print("5 - save")
        print("6 - exit")
        x = input("choose: ")
        if x == "1":
            n = input("name: ")
            if n in d:
                print("already exists")
            else:
                d[n] = []
                print("ok")
        elif x == "2":
            n = input("name: ")
            if n not in d:
                print("no such student")
            else:
                g = input("grade: ")
                if g.isdigit() and int(g) >= 0 and int(g) <= 100:
                    d[n].append(int(g))
                    print("ok")
                else:
                    print("wrong grade")
        elif x == "3":
            n = input("name: ")
            if n not in d:
                print("no such student")
            else:
                s = 0
                for g in d[n]:
                    s = s + g
                if len(d[n]) > 0:
                    print("average:", s / len(d[n]))
                else:
                    print("no grades")
        elif x == "4":
            s = 0
            c = 0
            for n in d:
                for g in d[n]:
                    s = s + g
                    c = c + 1
            if c > 0:
                print("course average:", s / c)
                if s / c < 60:
                    print("the course needs a factor of", 60 - s / c)
            else:
                print("no grades")
        elif x == "5":
            f = open("data.json", "w", encoding="utf-8")
            json.dump(d, f)
            f.close()
            print("saved")
        elif x == "6":
            break
        else:
            print("wrong choice")


run()
