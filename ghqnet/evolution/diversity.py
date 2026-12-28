"""Independent author assignments and common-position checks inside the match sandbox."""
import ast
import random

from .processes import parallel
from .sandbox import InvalidPolicy
from .storage import load_policy, read, save


# Each column is a different family. Rotate the particular algorithm within it.
IDEAS = (
    ("Monte Carlo planning with short, biased rollouts of complete turns and risk-aware selection.",
     "Sample plans by successive halving, scoring against a mixture of tactical and positional replies.",
     "Evolutionary search over full-turn action sequences with legal mutations and elite resampling."),
    ("Use a threat proof search. Build attacks backwards from an HQ capture and enumerate refutations.",
     "Build a constraint planner for forcing artillery nets, including every legal escape and counterattack.",
     "Use tactical AND/OR search for sacrifices, forced captures and counter-threats with static exchanges."),
    ("Use influence maps and shortest safe paths to coordinate a mobile encirclement of the HQ.",
     "Use a phase-based rule system with explicit missions, reserve allocation and a defensive fallback.",
     "Use a supply and mobility graph. Deny routes and reinforcement squares and exploit isolated units."),
)
OPENINGS = (0, 2, 3, 5, 8, 11)
MIN_DIFFERENT = 4


def assignments(number, population, elites):
    count = min(3 if population >= 9 else 2, population - elites)
    return {f"bot-{population - count + i + 1:02d}": family[(number - 1) % len(family)]
            for i, family in enumerate(IDEAS[:count])}


def validate_source(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and "shared_search" in (node.module or "").split("."):
            raise InvalidPolicy("Independent authors must implement their own planner")
        if isinstance(node, (ast.Attribute, ast.alias, ast.Name)):
            name = getattr(node, "attr", None) or getattr(node, "name", None) or getattr(node, "id", None)
            if name in ("analyze_json", "_Search") or "shared_search" in (name or "").split("."):
                raise InvalidPolicy("Implement the independent strategy without the stock or shared planner.")


def distance(left, right):
    if len(left) != len(OPENINGS) or len(right) != len(OPENINGS):
        raise ValueError("Incomplete strategy probes")
    return sum(a != b for a, b in zip(left, right))


class Probes:
    """Use the same hidden openings for all baselines, independent bots and revisions."""

    def __init__(self, root, directory, number, state, sandbox, log):
        self.sandbox = sandbox
        rng = random.Random(f"ghq-diversity-{sandbox.config['seed']}-{number}")
        self.tests = [(rng.getrandbits(62) * 2, turns) for turns in OPENINGS]
        policies = {}
        for location in dict.fromkeys(["seed", state["champion"], *state["elites"]]):
            info = load_policy(root, location)
            policies.setdefault(info["sha256"], location)
        file = directory / "references.json"
        if file.exists():
            saved = read(file)
            if saved["policies"] != policies:
                raise ValueError(f"Strategy reference policies changed in {file}")
            self.references = saved["positions"]
        else:
            log(f"Checking independent strategies against {len(policies)} reference policies")

            def baseline(location):
                return location, self.run(root / location / "policy.py")

            self.references = dict(parallel(policies.values(), baseline, sandbox.config["game_workers"],
                                            sandbox.stop))
            save(file, dict(policies=policies, positions=self.references))

    def run(self, path):
        return [self.sandbox.probe(path, seed, turns) for seed, turns in self.tests]

    def compare(self, bot, positions, peers):
        references = {**self.references, **peers}
        differences = {key: distance(positions, other) for key, other in references.items()
                       if key.split("/")[0] != bot}
        if min(differences.values()) < MIN_DIFFERENT:
            raise InvalidPolicy(f"Your strategy differed from another in only {min(differences.values())}"
                                f"/{len(OPENINGS)} positions. Change your actual decision process.")
        return differences
