#!/usr/bin/env python3
"""Generate candidate subdomain names for a supplied domain.

This script creates name candidates only. It does not perform DNS lookups or
verify that any generated subdomain actually exists.
"""

from __future__ import annotations

import random
import re
from pathlib import Path


FEMALE_NAMES = (
    "Adriana",
    "Alessia",
    "Angelica",
    "Anastasia",
    "Arabella",
    "Aurora",
    "Bianca",
    "Brielle",
    "Camilla",
    "Cassandra",
    "Catalina",
    "Celeste",
    "Chanel",
    "Chiara",
    "Claudia",
    "Dahlia",
    "Daniela",
    "Delilah",
    "Elena",
    "Eliana",
    "Elisa",
    "Emilia",
    "Esmeralda",
    "Eva",
    "Evelyn",
    "Felicia",
    "Fiona",
    "Gabriella",
    "Gia",
    "Giselle",
    "Helena",
    "Isabella",
    "Jade",
    "Jasmine",
    "Juliana",
    "Karina",
    "Katrina",
    "Kiara",
    "Lana",
    "Lara",
    "Laura",
    "Layla",
    "Leona",
    "Liliana",
    "Lola",
    "Lucia",
    "Luna",
    "Magdalena",
    "Marina",
    "Mila",
    "Nadia",
    "Natalia",
    "Natasha",
    "Nicole",
    "Noelle",
    "Olivia",
    "Ophelia",
    "Pamela",
    "Penelope",
    "Raven",
    "Rebecca",
    "Sabrina",
    "Samantha",
    "Selena",
    "Serena",
    "Sienna",
    "Sofia",
    "Stella",
    "Tatiana",
    "Valentina",
    "Vanessa",
    "Veronica",
    "Victoria",
    "Vivienne",
    "Zara",
    "Zoya",
    "Alina",
    "Amara",
    "Amber",
    "Ariana",
    "Athena",
    "Ayla",
    "Bella",
    "Bonnie",
    "Callista",
    "Carmen",
    "Carolina",
    "Celine",
    "Demi",
    "Desiree",
    "Dominique",
    "Eden",
    "Elaine",
    "Estelle",
    "Faith",
    "Francesca",
    "Freya",
    "Gloria",
    "Grace",
    "Hailey",
    "Harper",
    "Imogen",
    "Ines",
    "Irene",
    "Ivy",
    "Jacqueline",
    "Josephine",
    "Juliette",
    "Kaia",
    "Kendra",
    "Kira",
    "Lacey",
    "Leila",
    "Lexi",
    "Lilith",
    "Lorelei",
    "Madeleine",
    "Maia",
    "Margot",
    "Melanie",
    "Melody",
    "Mia",
    "Monica",
    "Morgan",
    "Myra",
    "Naomi",
    "Naya",
    "Nina",
    "Octavia",
    "Paloma",
    "Paris",
    "Paula",
    "Petra",
    "Priscilla",
    "Raquel",
    "Regina",
    "Rhea",
    "Rosie",
    "Roxanne",
    "Ruby",
    "Sadie",
    "Sasha",
    "Scarlett",
    "Simone",
    "Skye",
    "Sylvia",
    "Talia",
    "Tamara",
    "Tessa",
    "Thea",
    "Valeria",
    "Veda",
    "Vera",
    "Violet",
    "Whitney",
    "Yasmin",
    "Yvette",
    "Zoe",
    "Aisha",
    "Alessandra",
    "Alondra",
    "Amalia",
    "Annika",
    "Anya",
    "Beatrice",
    "Brigitte",
    "Calista",
    "Carina",
    "Cecelia",
    "Colette",
    "Cosima",
    "Daphne",
    "Davina",
    "Elodie",
    "Emmanuelle",
    "Estella",
    "Farah",
    "Flora",
    "Georgina",
    "Giana",
    "Hana",
    "Ingrid",
    "Isadora",
    "Ivana",
    "Jolie",
    "Karla",
    "Katia",
    "Larissa",
    "Lavinia",
    "Leonora",
    "Livia",
    "Loretta",
    "Luciana",
    "Marcella",
    "Marisol",
    "Mirella",
    "Nerissa",
    "Nola",
    "Oriana",
    "Roxana",
    "Samara",
    "Savannah",
    "Selene",
    "Shakira",
    "Soraya",
    "Stefania",
    "Tabitha",
    "Thalia",
    "Violetta",
    "Yasmina",
    "Zaria",
    "Adeline",
    "Aimee",
    "Alayah",
    "Anabel",
    "Ariella",
    "Avril",
    "Briana",
    "Capri",
    "Celina",
    "Clarissa",
    "Danica",
    "Elara",
    "Elina",
    "Elora",
    "Evelina",
    "Faye",
    "Gianna",
    "Iliana",
    "Kalina",
    "Katalina",
    "Kiana",
    "Liana",
    "Lisette",
    "Marissa",
    "Melina",
    "Mireya",
    "Nika",
    "Orielle",
    "Raina",
    "Romina",
    "Sabina",
    "Saskia",
    "Selina",
    "Shania",
    "Sheryl",
    "Solana",
    "Sonya",
    "Stefanie",
    "Suri",
    "Tiana",
    "Tiffany",
    "Valery",
    "Vanya",
    "Viviana",
    "Xenia",
    "Yara",
    "Zafira",
    "Zinnia",
    "Aaliyah",
    "Abril",
    "Acacia",
    "Alisa",
    "Amira",
    "Annalise",
    "Azalea",
    "Belen",
    "Catrina",
    "Eleanora",
    "Elvira",
    "Fiorella",
    "Galina",
    "Ilaria",
    "Isabela",
    "Julissa",
    "Kamila",
    "Lilou",
    "Malena",
    "Marcela",
    "Mireille",
    "Noemi",
    "Odessa",
    "Rafaela",
    "Renata",
    "Romy",
    "Salome",
    "Sorina",
    "Vesper",
    "Zuleika",
    "alice",
    "amelia",
    "anna",
    "aria",
    "ava",
    "bella",
    "camila",
    "caroline",
    "charlotte",
    "chloe",
    "clara",
    "diana",
    "elena",
    "ella",
    "emily",
    "emma",
    "eva",
    "grace",
    "hannah",
    "isabella",
    "julia",
    "kate",
    "laura",
    "lily",
    "lucy",
    "madison",
    "maria",
    "mia",
    "natalia",
    "nora",
    "olivia",
    "paula",
    "rachel",
    "ruby",
    "samantha",
    "sarah",
    "sofia",
    "sophia",
    "victoria",
    "zoe",
)

# Domain labels must be 1-63 characters, begin/end with alphanumeric characters,
# and may contain hyphens in between. At least one dot is required.
DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]{2,63}$"
)


def normalize_domain(value: str) -> str | None:
    """Return a normalized domain, or None if the input is invalid."""
    domain = value.strip().lower().rstrip(".")
    domain = re.sub(r"^https?://", "", domain)
    domain = domain.split("/", 1)[0]

    if not DOMAIN_PATTERN.fullmatch(domain):
        return None
    return domain


def ask_for_domain() -> str:
    while True:
        domain = normalize_domain(
            input("Enter the main domain (for example, example.com): ")
        )
        if domain:
            return domain
        print("Invalid domain. Enter a domain such as example.com (without a path).")


def ask_for_count() -> int:
    while True:
        value = input("How many candidate subdomains should be generated? ").strip()
        try:
            count = int(value)
        except ValueError:
            print("Enter a whole number.")
            continue

        if not 1 <= count <= 100_000:
            print("Enter a number from 1 to 100000.")
            continue
        return count


def generate_candidates(domain: str, count: int) -> list[str]:
    """Create unique female-name-based and numbered subdomain candidates."""
    candidates: set[str] = set()

    while len(candidates) < count:
        pattern = random.randrange(4)
        first = random.choice(FEMALE_NAMES).lower()

        if pattern == 0:
            label = first
        elif pattern == 1:
            label = f"{first}{random.randint(1, 9999)}"
        elif pattern == 2:
            label = f"{first}-{random.choice(FEMALE_NAMES).lower()}"
        else:
            label = f"{first}{random.randint(10, 999)}-{random.choice(FEMALE_NAMES).lower()}"

        candidates.add(f"{label}.{domain}")

    return sorted(candidates)


def main() -> None:
    print(
        "This program generates candidate names only; it does not verify DNS existence.\n"
    )
    domain = ask_for_domain()
    count = ask_for_count()
    candidates = generate_candidates(domain, count)

    output_path = Path("output.txt")
    output_path.write_text("\n".join(candidates) + "\n", encoding="utf-8")

    print(f"Generated {len(candidates)} candidates.")
    print(f"Saved them to {output_path.resolve()}")
    print("Note: generated candidates are not verified DNS records.")


if __name__ == "__main__":
    main()
