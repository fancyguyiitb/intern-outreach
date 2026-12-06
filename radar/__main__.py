from .cli import main

# guard needed: the HTML parser process pool re-imports __main__ on Windows
if __name__ == "__main__":
    main()
