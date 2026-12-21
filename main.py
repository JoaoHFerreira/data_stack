from src.cleanup.dataset import DatasetCleaner
from src.ingestion.kaggle import KaggleDatasetDownloader

EXIT_CHOICE = "0"
INVALID_OPTION = "Invalid option!"


class DatasetManagementMenu:
    """Submenu that lists and deletes downloaded datasets until the user goes back."""

    def run(self):
        while (choice := self._ask_choice()) != EXIT_CHOICE:
            self._run_choice(choice, DatasetCleaner())

    @staticmethod
    def _ask_choice():
        print("\n=== Dataset Management ===")
        print("1. List Datasets")
        print("2. Delete Specific Dataset")
        print("3. Delete All Datasets")
        print("0. Back to Main Menu")
        return input("\nSelect option: ")

    @staticmethod
    def _run_choice(choice, cleaner):
        match choice:
            case "1":
                cleaner.run("list")
            case "2":
                cleaner.run("delete_specific", input("Enter dataset name to delete: "))
            case "3":
                cleaner.run("delete_all")
            case _:
                print(INVALID_OPTION)


class MainMenu:
    """Top-level interactive menu of the Kaggle CLI."""

    def run(self):
        while (choice := self._ask_choice()) != EXIT_CHOICE:
            self._run_choice(choice)
        print("Goodbye!")

    @staticmethod
    def _ask_choice():
        print("\n=== Data Stack Menu ===")
        print("1. Pull Kaggle Dataset")
        print("2. Manage Datasets")
        print("0. Exit")
        return input("\nSelect option: ")

    @staticmethod
    def _run_choice(choice):
        match choice:
            case "1":
                KaggleDatasetDownloader().run(input("Enter dataset name (e.g., titanic): "))
            case "2":
                DatasetManagementMenu().run()
            case _:
                print(INVALID_OPTION)


def main():
    MainMenu().run()


if __name__ == "__main__":
    main()
