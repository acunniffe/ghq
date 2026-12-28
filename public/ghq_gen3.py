"""GHQ opponents based on run-003, generation 3, revised Bot 08.

Source policy SHA-256 9cf4db863c9ae869b194d9f88f07a297cb9518d1dd66790b514de7d34ac56d5d.
Hard uses the original planner at its tournament clock. The other levels
stop at earlier stages of that planner. No experiment files are needed.
"""
import json
import random
import sys
import time
from types import SimpleNamespace

if sys.platform == "emscripten":  # Pyodide loads these files side by side.
    import engine as e
    import search as cpu
else:
    from ghqnet.rules import e, cpu


TURN_MS = {"easy": 150, "medium": 250, "hard": 1000}


Q, I, F, P = e.HQ, e.INFANTRY, e.ARMORED_INFANTRY, e.AIRBORNE_INFANTRY
R, T, H = e.ARTILLERY, e.ARMORED_ARTILLERY, e.HEAVY_ARTILLERY
B = e.BB_SQUARES
N = e.BB_REGULAR_MOVES
A = e.BB_ADJACENT_SQUARES
HOME = (e.BB_RANK_1, e.BB_RANK_8)
FIRE = cpu.FIRE_LINES
ADV = cpu.ADVANCE
NEAR = cpu.RADIUS_TWO
WIDE = cpu.RADIUS_THREE
SCAN = e.scan_forward
COUNT = int.bit_count
ALL = e.BB_ALL
VALUE = (0, 100, 1.12, 1.83, 3.55, 3.22, 4.68, 4.87)
RESERVE = (0, 0, .76, 1.28, 2.62, 2.57, 3.77, 3.88)
DEPLOY = (0, 0, 1.05, 1.73, 3.55, 1.62, 2.52, 2.65)
WIN = 10000.0
LOCK = 7000.0
DRAW = 2
DIST = tuple(tuple(e.square_distance(s, q) * .72 +
                   e.square_manhattan_distance(s, q) * .28
                   for s in range(64)) for q in range(64))
FOUR = tuple(sum(B[s] for s in range(64) if e.square_distance(s, q) <= 4)
             for q in range(64))
ORIGINS = tuple(tuple(sum(B[s] for s in range(64)
                          if any(ray & B[q] for ray in FIRE[heavy][s]))
                      for q in range(64)) for heavy in (0, 1))
LONG_STEPS = tuple(tuple((B[t], e.between(s, t))
                         for t in SCAN(e.BB_ARMORED_MOVES[s] & ~N[s]))
                   for s in range(64))


def adjacent(mask):
    return (((mask << 8) | (mask >> 8) |
             ((mask & ~e.BB_FILE_H) << 1) |
             ((mask & ~e.BB_FILE_A) >> 1)) & ALL)


def guns(b):
    return b.artillery | b.armored_artillery | b.heavy_artillery


def soldiers(b):
    return b.infantry | b.armored_infantry | b.airborne_infantry


def victim_value(b, s):
    p = b.piece_type_at(s)
    if p == P and not B[s] & HOME[b.color_at(s)]:
        return VALUE[I]
    return VALUE[p] if p is not None else 0.0


def line(b, s):
    return FIRE[bool(B[s] & b.heavy_artillery)][s][b.get_orientation(s)]


def settle(b, record=None, uncertain=None):
    # The masked generator retains all mandatory moves. Requery after each
    # capture because the next permissible victims can change.
    while True:
        if not b.hq & b.occupied_co[0]:
            return 1
        if not b.hq & b.occupied_co[1]:
            return 0
        if b.turn_moves:
            return None
        if b.did_accept_draw:
            result = b.outcome()
            if result is not None:
                return DRAW if result.winner is None else result.winner
        mandatory = [m for m in b.generate_legal_moves(0, 0)
                     if m.name == 'AutoCapture']
        if not mandatory:
            c = b.turn
            own = b.occupied_co[c]
            q = (own & b.hq).bit_length() - 1
            free = ALL & ~b.occupied & ~b.bombarded_co[not c]
            if not (own & guns(b) or N[q] & free or
                    (free & HOME[c] and any(b.reserves[c]))):
                result = b.outcome()
                if result is not None:
                    return DRAW if result.winner is None else result.winner
            return None
        if uncertain is not None and len(mandatory) > 1 and mandatory[0].auto_capture_type == 'free':
            uncertain.append(True)
        own_hq = b.hq & b.occupied_co[b.turn]
        def priority(m):
            s = m.capture_preference
            v = victim_value(b, s)
            if B[s] & guns(b) and line(b, s) & own_hq:
                v += 12
            return v, s
        move = max(mandatory, key=priority)
        if record is not None:
            record.append(move.uci())
        b.push(move)


def sealed(b):
    # Conservative escape test at a settled turn boundary. Give the defender
    # free clearance of friendly blockers, ignore engagement restrictions and
    # allow every geometrically possible infantry capture in each wave.
    # Failure even with these advantages identifies a particularly strong trap.
    c = b.turn
    enemy = not c
    own = b.occupied_co[c]
    qbit = own & b.hq
    q = qbit.bit_length() - 1
    fire = b.bombarded_co[enemy]
    remaining = b.occupied_co[enemy]
    if (b.did_offer_draw or not fire & qbit or
            N[q] & ~(fire | remaining)):
        return False
    inf = own & soldiers(b)
    armor = inf & b.armored_infantry
    base = 0
    if inf & b.airborne_infantry & HOME[c]:
        base = ALL
    else:
        for s in SCAN(inf):
            base |= N[s]
        if any(b.reserves[c].get_count(p) for p in (I, F, P)):
            base |= HOME[c]
    art = guns(b) & remaining
    for _ in range(3):
        if not fire & qbit or N[q] & ~(fire | remaining):
            return False
        reach = base
        for s in SCAN(armor):
            for bit, between in LONG_STEPS[s]:
                if not between & fire:
                    reach |= bit
        land = reach & ~remaining & ~fire & ~qbit
        removable = adjacent(land) & remaining
        if removable & b.hq:
            return False
        if not removable:
            return True
        remaining &= ~removable
        if removable & art:
            art &= remaining
            fire = 0
            for s in SCAN(art):
                fire |= line(b, s)
    return bool(fire & qbit and not N[q] & ~(fire | remaining))


class Field:
    __slots__ = ('c', 'own', 'inf', 'art', 'hq', 'fire', 'adj', 'empty',
                 'steps', 'land', 'ground', 'strike', 'walk_strike',
                 'pairs', 'assault', 'lanes', 'air', 'exits', 'masks',
                 'shooters', 'last_gun')

    def __init__(self, b, c):
        self.c = c
        self.own = own = b.occupied_co[c]
        self.inf = inf = own & soldiers(b)
        self.art = own & guns(b)
        self.hq = (own & b.hq).bit_length() - 1
        self.fire = b.bombarded_co[c]
        self.adj = b.adjacent_infantry_squares_co[c]
        self.masks = masks = cpu._mobility_masks(b, c)
        self.empty = masks[4]
        self.exits = N[self.hq] & self.empty
        other_q = (b.hq & b.occupied_co[not c]).bit_length() - 1
        lanes = A[other_q] & ~b.adjacent_infantry_squares_co[not c]
        used = b.turn_pieces if b.turn == c else 0
        self.air = inf & b.airborne_infantry & HOME[c] & ~used
        steps = [0] * 64
        land = ground = touch = pairs = 0
        arrivals = sources = 0
        for s in SCAN(inf):
            bit = B[s]
            dest = 0 if bit & used else cpu._safe_destinations(b, s, c, masks)
            steps[s] = dest
            land |= dest
            if not bit & self.air:
                ground |= dest
            possible = dest | bit
            attacks = adjacent(possible)
            pairs |= attacks & touch
            touch |= attacks
            if possible & lanes:
                arrivals |= possible & lanes
                sources += 1
        supply = sum(b.reserves[c].get_count(p) for p in (I, F, P))
        if supply:
            dest = HOME[c] & self.empty
            ground |= dest
            land |= dest
            attacks = adjacent(dest)
            pairs |= attacks & touch
            if supply >= 2:
                pairs |= attacks
            if dest & lanes:
                arrivals |= dest & lanes
                sources += min(2, supply)
        self.steps = steps
        self.land = land
        self.ground = ground
        self.pairs = pairs
        self.lanes = arrivals
        self.assault = sources >= 2 and COUNT(arrivals) >= 2
        clear = ~b.adjacent_infantry_squares_co[not c]
        self.strike = adjacent(land & clear)
        self.walk_strike = adjacent(ground & clear)
        self.last_gun = COUNT(self.art) == 1 and not any(
            b.reserves[c].get_count(p) for p in (R, T, H))
        self.shooters = 0
        for s in SCAN(self.art & FOUR[other_q] & ~used):
            bit = B[s]
            possible = bit | cpu._safe_destinations(b, s, c, masks)
            if possible & ORIGINS[bool(bit & b.heavy_artillery)][other_q]:
                self.shooters |= bit


def army_score(b, us, them):
    c = us.c
    active = b.turn == c
    q, target = us.hq, them.hq
    d = DIST[target]
    advance = ADV[c]
    reserve = b.reserves[c]
    score = sum(RESERVE[p] * n for p, n in reserve)
    if us.art or any(reserve.get_count(p) for p in (R, T, H)):
        score += .8
    close = COUNT(NEAR[q] & them.inf)
    guards = COUNT(N[q] & us.inf)
    flights = COUNT(us.exits & ~them.adj)
    score += .115 * min(3, guards) + .092 * min(4, flights)
    score -= .085 * max(0, advance[q] - 1)
    score -= .115 * close + .34 * COUNT(A[q] & them.inf)
    score -= .12 * COUNT(NEAR[q] & them.art)
    if not flights:
        score -= .19 + .14 * close
    if not us.exits and them.art & WIDE[q]:
        score -= .23
    # Anticipate an artillery move before the HQ is actually bombarded.
    # Friendly occupancy can be cleared, but consumes another action.
    incoming = them.shooters if not active else them.shooters & ~us.strike
    if incoming and not B[q] & them.fire:
        count = COUNT(incoming)
        cramped = max(0, 3 - COUNT(us.exits))
        exposure = .13 + .15 * cramped + .11 * max(0, 2 - flights)
        if count >= 2:
            exposure += .32 + .19 * cramped
        if COUNT(N[q]) <= 5 and count >= 2:
            exposure += .29
        score -= exposure * (.52 if active else 1.0)
    if us.assault:
        score += 17.0 if active else 1.25
    score += .32 * COUNT(A[target] & (us.ground | us.inf) & ~them.adj)
    score += .17 * COUNT(NEAR[target] & us.inf)
    score += .09 * COUNT(WIDE[target] & us.art)

    for s in SCAN(us.inf):
        bit = B[s]
        at_home = bool(bit & b.airborne_infantry & HOME[c])
        armored = bool(bit & b.armored_infantry)
        value = VALUE[P] if at_home else VALUE[F] if armored else VALUE[I]
        score += value
        if at_home:
            score += .008 * min(26, COUNT(us.steps[s]))
        else:
            score += .054 * advance[s] + .079 * (8 - d[s])
            score += .079 * max(0.0, 4.5 - d[s])
            score += .017 * min(10, COUNT(us.steps[s]))
            score += .043 * min(3, COUNT(N[s] & us.inf))
            if advance[s] >= 4 and not NEAR[s] & (us.inf ^ bit):
                score -= .105 * (advance[s] - 3)
        if bit & them.adj:
            score -= .065
        if bit & them.pairs and COUNT(A[s] & (them.land | them.inf)) >= 2:
            protection = COUNT(N[s] & us.inf)
            risk = (.42 if not active else .115) * value
            score -= risk / (1 + .34 * protection)

    effective = 0
    air_costs = []
    for s in SCAN(us.art):
        bit = B[s]
        p = b.piece_type_at(s)
        v = VALUE[p]
        ray = line(b, s)
        support = COUNT(N[s] & us.inf)
        score += v + .091 * advance[s] + .114 * (8 - d[s])
        score += .105 * max(0.0, 4.6 - d[s])
        score += .079 * min(2, support)
        score += .019 * COUNT(N[s] & us.empty)
        if bit & them.strike:
            if bit & them.walk_strike:
                score -= v * (.145 if active else .84)
            else:
                air_costs.append(max(.55, v - 1.62) * (.22 if active else .91))
        else:
            effective |= ray
        if advance[s] >= 4 and not NEAR[s] & us.inf:
            score -= .14 * (advance[s] - 3)
            if COUNT(NEAR[s] & them.inf) >= 2:
                score -= .24
        if bit & them.adj:
            score -= .17
        if us.last_gun and NEAR[s] & them.inf and not NEAR[s] & us.inf:
            destinations = cpu._safe_destinations(b, s, c, us.masks)
            retreats = destinations & ~them.walk_strike & ~them.adj
            score -= .28 + .22 * max(0, 3 - COUNT(retreats))
            if not retreats and bit & them.strike:
                score -= .55
    if air_costs:
        score -= .81 * max(air_costs) + .19 * sum(air_costs)

    score += .049 * COUNT(us.fire)
    score += .056 * COUNT(us.fire & WIDE[target])
    score += .091 * COUNT(us.fire & N[target])
    score += .042 * COUNT(us.fire & HOME[them.c])
    score += .048 * COUNT(us.fire & ~us.own)
    score += .065 * COUNT(effective & them.own)
    if B[target] & effective:
        exits = COUNT(them.exits)
        safe = COUNT(them.exits & ~us.adj)
        score += 1.02 + .28 * max(0, 3 - exits)
        if not safe:
            score += .64
        if not exits:
            score += 2.8
            if not N[target] & ~(us.fire | us.own):
                score += 1.35
    casualties = 0
    for s in SCAN(effective & them.own & ~b.hq):
        bit = B[s]
        value = victim_value(b, s)
        if bit & them.inf:
            exits = them.steps[s]
        else:
            exits = cpu._safe_destinations(b, s, them.c, them.masks)
        n = COUNT(exits)
        pressure = .25 + .068 * value + .095 * max(0, 3 - n)
        if not n:
            pressure += .36 * value
        score += min(.83 * value, pressure)
        casualties += 1
    score += .62 * max(0, casualties + int(bool(effective & B[target])) - 3)
    return score


def fitness(b, c):
    us = Field(b, c)
    them = Field(b, not c)
    return army_score(b, us, them) - army_score(b, them, us)


def actor(m):
    if m.name == 'Skip':
        return -1
    if m.name == 'AutoCapture':
        return -2
    if m.name == 'Reinforce':
        return 64 + m.unit_type
    return m.from_square


def ranked_moves(b):
    moves = list(b.generate_legal_moves())
    c = b.turn
    enemy_hq = b.hq & b.occupied_co[not c]
    for m in moves:
        if m.name != 'Skip' and m.capture_preference is not None:
            if B[m.capture_preference] & enemy_hq:
                return [m]
    us = Field(b, c)
    them = Field(b, not c)
    distance = DIST[them.hq]
    adv = ADV[c]
    check = bool(B[us.hq] & them.fire)
    checkers = 0
    if check:
        for s in SCAN(them.art):
            if line(b, s) & B[us.hq]:
                checkers |= B[s]
    exposed = them.land & ~us.adj
    endangered = us.art & them.strike
    shield = adjacent(endangered) & exposed
    target_ring = N[them.hq]
    blocked_flight = N[us.hq] & ~them.fire
    ready = 3 - b.turn_moves
    alert = bool(them.shooters and COUNT(us.exits) <= 2)

    def order(m):
        if m.name == 'Skip':
            return -8.0
        if m.name == 'AutoCapture':
            return 100 + victim_value(b, m.capture_preference)
        dest = m.to_square
        bit = B[dest]
        drop = m.name == 'Reinforce'
        if drop:
            p = m.unit_type
            src = None
            source = 0
            v = DEPLOY[p]
            progress = 0.0
        else:
            src = m.from_square
            source = B[src]
            p = b.piece_type_at(src)
            v = 0.0
            progress = distance[src] - distance[dest]
            if src != dest:
                if source & them.fire:
                    v += 2.65 + .73 * VALUE[p] if p != Q else 32.0
                if source & endangered:
                    v += 2.9 if source & them.walk_strike else 1.6
                if check and not us.exits and source & blocked_flight and ready > 1:
                    v += 12
                elif alert and source & blocked_flight and ready > 1:
                    v += 2.25
        cap = m.capture_preference
        if cap is not None:
            v += 3.9 + 2.1 * victim_value(b, cap)
            if B[cap] & checkers:
                v += 40
        if p == Q:
            v += .49 * COUNT(N[dest] & us.inf)
            v += .21 * COUNT(N[dest] & us.empty)
            v -= .58 * COUNT(NEAR[dest] & them.inf)
            v -= .73 * COUNT(N[dest] & them.fire)
            v -= .3 * adv[dest]
            if not check:
                v -= 1.6
                if them.assault:
                    v += 7.5
                if alert:
                    v += 3.4 + .26 * COUNT(N[dest] & ~them.fire)
            return v
        if p in (I, F, P):
            if not drop and p == P and source & HOME[c] and not bit & HOME[c]:
                v -= 3.55
            v += .58 * progress + .09 * adv[dest]
            v += .17 * COUNT(N[dest] & us.inf & ~source)
            v += .22 * COUNT(N[dest] & us.art)
            if endangered and adjacent(A[dest]) & endangered:
                v += .88
            if bit & A[them.hq]:
                v += 1.4
                if us.assault and bit & us.lanes and ready >= 2:
                    v += 28
            if bit & target_ring:
                v += .53
            contact = A[dest] & them.inf
            if contact:
                if ready > 1 and contact & us.pairs:
                    v += 2.65 if COUNT(contact) == 1 else .65
                elif cap is None:
                    v -= .42 * COUNT(contact)
            if them.assault and (bit & them.lanes or A[dest] & them.lanes):
                v += 4.1
            if bit & them.pairs and cap is None:
                v -= .26
            return v
        orientation = (e.ORIENT_N if c == e.RED else e.ORIENT_S) if drop else m.orientation
        ray = FIRE[p == H][dest][orientation]
        hit = ray & them.own
        v += .48 * progress + .075 * adv[dest]
        v += .12 * COUNT(ray & ~us.own) + .08 * COUNT(ray & ~us.fire)
        v += .22 * COUNT(ray & target_ring)
        v += .16 * COUNT(N[dest] & us.inf)
        if hit & enemy_hq:
            v += 4.8 if not us.fire & enemy_hq else 1.6
        v += 2.13 * COUNT(hit & them.art) + 1.22 * COUNT(hit & them.inf)
        v += .72 * COUNT(hit & them.air)
        if bit & them.fire:
            v -= 5
        if A[dest] & exposed & ~ray:
            v -= 3.6 if bit & them.walk_strike else 2.15
        if shield and ray & shield:
            v += (3.7 if us.fire & enemy_hq else 1.28) * COUNT(ray & shield)
        if them.assault and ray & them.lanes:
            v += 4.6
        if source == bit:
            v -= .39
        return v

    moves.sort(key=order, reverse=True)
    return moves


class Branch:
    __slots__ = ('board', 'moves', 'legal', 'groups', 'leaders', 'children', 'cursor')

    def __init__(self, b):
        self.board = b
        self.moves = None
        self.children = {}
        self.cursor = 0

    def prepare(self):
        if self.moves is not None:
            return
        self.moves = ranked_moves(self.board)
        self.legal = set(self.moves)
        groups = {}
        for m in self.moves:
            groups.setdefault(actor(m), []).append(m)
        self.groups = groups
        self.leaders = [group[0] for group in groups.values()]

    def pick(self, rng, wanted, avoid, greedy):
        if wanted is not None and wanted in self.legal:
            return wanted
        if len(self.moves) == 1:
            return self.moves[0]
        if wanted is not None and wanted.name not in ('Skip', 'AutoCapture'):
            group = self.groups.get(actor(wanted), ())
            for m in group:
                if m.name not in ('Skip', 'AutoCapture') and m.to_square == wanted.to_square:
                    return m
            if group and rng.random() < .58:
                return group[int(len(group) * rng.random() ** 3)]
        if greedy:
            return self.moves[0]
        roll = rng.random()
        if avoid is not None and roll < .27:
            choices = self.groups.get(actor(avoid), self.moves)
        elif roll < .45:
            choices = self.leaders
        else:
            choices = self.moves
        n = len(choices)
        for _ in range(4):
            u = rng.random()
            if u < .23:
                m = choices[0]
            elif u < .63:
                m = choices[int(min(n, 10) * rng.random() ** 2)]
            elif u < .92:
                m = choices[int(n * rng.random() ** 3)]
            else:
                m = rng.choice(choices)
            if m != avoid:
                return m
        return self.moves[0] if self.moves[0] != avoid else self.moves[1]


def salvo_blocks(b, root, us, them, check_time):
    # Construct linked artillery genes by joining distinct batteries' firing
    # footprints around the HQ. Each battery can also retain its old line.
    # The resulting templates still pass through legal replay and evaluation.
    if not us.shooters or not us.art:
        return []
    q = them.hq
    zone = N[q] | B[q]
    groups = []
    moving = 0
    for s in SCAN(us.art & FOUR[q] & ~b.turn_pieces):
        options = {}
        heavy = bool(B[s] & b.heavy_artillery)
        for m in root.groups.get(s, ()):
            if m.name != 'MoveAndOrient':
                continue
            bit = B[m.to_square]
            ray = FIRE[heavy][m.to_square][m.orientation]
            cover = (ray | bit) & zone
            if not cover:
                continue
            merit = .26 * COUNT(ray & them.own) + .04 * COUNT(ray)
            merit += .12 * COUNT(N[m.to_square] & us.inf)
            merit -= .36 * bool(A[m.to_square] & them.land & ~us.adj & ~ray)
            prev = options.get(cover)
            if prev is None or merit > prev[0]:
                options[cover] = (merit, m, bit, ray)
        if not options:
            continue
        stay = line(b, s)
        choices = [(0.0, None, B[s], stay)] + list(options.values())
        choices.sort(key=lambda x: 4 * bool(x[3] & B[q]) +
                     COUNT((x[2] | x[3]) & zone) + x[0], reverse=True)
        groups.append((s, choices[:11] + ([choices[-1]] if len(choices) > 11 and choices[-1][1] is None else [])))
        moving |= B[s]
    if not groups:
        return []
    fixed = us.own & ~moving
    fixed_fire = 0
    for s in SCAN(us.art & ~moving):
        fixed_fire |= line(b, s)
    initial = (fixed | fixed_fire) & zone
    # Key the small combinations table by the local coverage and action cost.
    states = {(initial, 0): (0.0, (), fixed, fixed_fire)}
    limit = 3 - b.turn_moves
    for s, choices in groups:
        check_time()
        if not any(entry[1] is None for entry in choices):
            choices.append((0.0, None, B[s], line(b, s)))
        next_states = {}
        for (covered, n), (quality, seq, occupied, rays) in states.items():
            for merit, m, bit, ray in choices:
                cost = n + int(m is not None)
                if cost > limit or bit & occupied:
                    continue
                cover = covered | ((bit | ray) & zone)
                value = quality + merit
                key = (cover, cost)
                old = next_states.get(key)
                if old is not None and old[0] >= value:
                    continue
                next_states[key] = (value, seq if m is None else seq + (m,),
                                    occupied | bit, rays | ray)
        if len(next_states) > 72:
            keep = sorted(next_states, key=lambda k: 6 * bool(k[0] & B[q]) +
                          COUNT(k[0]) - .12 * k[1] + .1 * next_states[k][0], reverse=True)[:72]
            next_states = {k: next_states[k] for k in keep}
        states = next_states
    ranked = []
    for (covered, n), (quality, seq, occupied, rays) in states.items():
        if not seq or not rays & B[q]:
            continue
        openings = COUNT(zone & ~covered)
        if openings > 3:
            continue
        land = them.land & ~us.adj & ~rays & ~occupied
        vulnerable = COUNT(adjacent(land) & (occupied & ~fixed))
        merit = quality - 3.25 * openings - .81 * vulnerable - .16 * n
        merit += .42 * COUNT(rays & them.exits)
        ranked.append((merit, seq))
    ranked.sort(key=lambda x: x[0], reverse=True)
    result = []
    for _, seq in ranked:
        if seq not in result:
            result.append(seq)
        if len(result) == 3:
            break
    return result


def evacuation_blocks(b, root, us, them):
    # An evacuation may require moving a friendly blocker first. Explicitly
    # link the clearance to the HQ move so neither gene has to win on its own.
    q = us.hq
    if b.turn_pieces & B[q]:
        return []
    routes = []
    for m in root.groups.get(q, ()):
        if m.name == 'Move':
            routes.append((m,))
    if b.turn_moves < 2:
        clearable = N[q] & us.own & ~them.fire & ~b.turn_pieces
        for s in SCAN(clearable):
            count = 0
            for m in root.groups.get(s, ()):
                if m.name not in ('Move', 'MoveAndOrient') or m.to_square == s:
                    continue
                routes.append((m, e.Move.move(q, s)))
                count += 1
                if count >= 2:
                    break
    def escape_quality(seq):
        dest = seq[-1].to_square
        space = N[dest] & ~them.fire & (~b.occupied | B[q])
        if len(seq) == 2:
            space &= ~B[seq[0].to_square]
        return (COUNT(space & ~them.adj) + .35 * COUNT(space) -
                .65 * COUNT(NEAR[dest] & them.inf) -
                .45 * COUNT(NEAR[dest] & them.art) - .1 * len(seq))
    routes.sort(key=escape_quality, reverse=True)
    diverse = []
    seen = set()
    for seq in routes:
        dest = seq[-1].to_square
        if dest not in seen:
            diverse.append(seq)
            seen.add(dest)
    for seq in routes:
        if seq not in diverse:
            diverse.append(seq)
    return diverse[:6]


class Plan:
    __slots__ = ('genes', 'board', 'status', 'value', 'key', 'penalty', 'actions')

    def __init__(self, genes, board, status, value, key, penalty):
        self.genes = genes
        self.board = board
        self.status = status
        self.value = value
        self.key = key
        self.penalty = penalty
        self.actions = frozenset(genes)


class StopEvolution(Exception):
    pass


class Population:
    def __init__(self, board, rng, history=None, width=22):
        self.root = Branch(board)
        self.rng = rng
        self.c = board.turn
        self.length = 3 - board.turn_moves
        self.history = history
        self.width = width
        self.elite = []
        self.new = []
        self.members = {}
        self.best = None
        self.until = 0.0
        self.blocks = []
        self.alert = False
        self.seeded = False

    def check(self):
        if time.monotonic() >= self.until or (self.best is not None and self.best.value >= LOCK):
            raise StopEvolution

    def extend(self, node, m, genes):
        if m in node.children:
            return node.children[m]
        self.check()
        b = node.board.copy()
        b.push(m)
        if b.turn == self.c and b.hq & b.occupied_co[not self.c]:
            child = Branch(b)
            node.children[m] = child
            return child
        uncertain = []
        status = settle(b, uncertain=uncertain)
        key = cpu.state_key(b)
        if key not in self.members:
            penalty = 0.0
            if status is not None:
                v = 0.0 if status == DRAW else WIN if status == self.c else -WIN
            elif not uncertain and b.turn != self.c and sealed(b):
                v = LOCK
            else:
                if self.history is not None:
                    seen = self.history.get(key, 0)
                    penalty = .94 * seen * seen
                v = fitness(b, self.c) - penalty
            plan = Plan(genes + (m,), b, status, v, key, penalty)
            self.members[key] = plan
            self.new.append(plan)
            if self.best is None or v > self.best.value:
                self.best = plan
        node.children[m] = None
        return None

    def trial(self, template=(), change=-1, old=None, greedy=False, extra=1):
        node = self.root
        genes = ()
        for i in range(self.length):
            self.check()
            node.prepare()
            self.check()
            wanted = template[i] if i < len(template) else None
            avoid = old if i == change else None
            m = node.pick(self.rng, wanted, avoid, greedy)
            child = self.extend(node, m, genes)
            if i == self.length - 1 and extra:
                while extra and node.cursor < len(node.moves):
                    a = node.moves[node.cursor]
                    node.cursor += 1
                    if a not in node.children:
                        self.extend(node, a, genes)
                        extra -= 1
            if child is None:
                return
            genes += (m,)
            node = child

    def seed_tactics(self):
        self.check()
        b = self.root.board
        us = Field(b, self.c)
        them = Field(b, not self.c)
        self.alert = bool(B[us.hq] & them.fire or them.assault or
                          (them.shooters and COUNT(us.exits) <= 3))
        defense = evacuation_blocks(b, self.root, us, them) if self.alert else []
        attack = salvo_blocks(b, self.root, us, them, self.check)
        if self.history is None:
            defense = defense[:3]
            attack = attack[:2]
        for i in range(max(len(attack), len(defense))):
            for blocks in (attack, defense):
                if i < len(blocks):
                    seq = blocks[i]
                    self.blocks.append(seq)
                    self.trial(seq, greedy=True, extra=2)
        if us.last_gun:
            s = us.art.bit_length() - 1
            if NEAR[s] & them.inf and not NEAR[s] & us.inf:
                options = [m for m in self.root.groups.get(s, ())
                           if m.name == 'MoveAndOrient' and m.to_square != s]
                if options:
                    def safety(m):
                        t = m.to_square
                        ray = FIRE[bool(B[s] & b.heavy_artillery)][t][m.orientation]
                        open_paths = N[t] & (us.empty | B[s]) & ~them.walk_strike & ~them.adj
                        return (COUNT(open_paths) + .65 * COUNT(NEAR[t] & us.inf) -
                                2.8 * bool(A[t] & them.land & ~us.adj & ~ray) -
                                .35 * COUNT(NEAR[t] & them.inf) + .15 * COUNT(ray & them.own))
                    seq = (max(options, key=safety),)
                    self.blocks.append(seq)
                    self.trial(seq, greedy=True, extra=2)

    def select(self):
        candidates = self.elite + self.new
        self.new = []
        candidates.sort(key=lambda x: x.value, reverse=True)
        chosen = []
        deferred = []
        for p in candidates:
            if len(chosen) >= self.width:
                break
            if len(chosen) >= 4 and sum(len(p.actions & q.actions) >= 2 for q in chosen) >= 3:
                deferred.append(p)
            else:
                chosen.append(p)
        chosen.extend(deferred[:self.width - len(chosen)])
        chosen.sort(key=lambda x: x.value, reverse=True)
        self.elite = chosen

    def parent(self):
        return self.elite[int(len(self.elite) * self.rng.random() ** 2.4)]

    def offspring(self):
        rng = self.rng
        if self.blocks and self.elite and rng.random() < .15:
            # Inherit a linked maneuver as a unit, then borrow the remaining
            # genes from an elite. Replaying repairs collisions and captures.
            block = self.blocks[rng.randrange(len(self.blocks))]
            actors = {actor(m) for m in block}
            spare = [m for m in self.parent().genes
                     if m.name != 'Skip' and actor(m) not in actors]
            if spare and len(block) < self.length and rng.random() < .35:
                child = [spare[0]] + list(block) + spare[1:]
            else:
                child = list(block) + spare
            if len(block) == self.length:
                j = rng.randrange(self.length)
                old = child[j]
                child[j] = None
                self.trial(child, j, old, extra=2)
            else:
                self.trial(child, extra=3)
            return
        r = rng.random()
        if r < .16 or not self.elite:
            self.trial(extra=2)
            return
        a = self.parent().genes
        j = rng.randrange(len(a))
        if r < .46:
            child = list(a)
            child[j] = None
            self.trial(child, j, a[j], extra=2)
        elif r < .67:
            child = [m for k, m in enumerate(a) if k != j and m.name != 'Skip']
            if len(child) == 2 and rng.random() < .4:
                child.reverse()
            self.trial(child, len(child), a[j], extra=4)
        elif r < .88:
            other = self.parent().genes
            cut = rng.randrange(1, self.length + 1)
            child = list(a[:cut])
            if child and child[-1].name == 'Skip':
                child.pop()
            for m in other:
                if m.name != 'Skip' and m not in child:
                    child.append(m)
            if len(child) > 1 and rng.random() < .37:
                rng.shuffle(child)
            self.trial(child, extra=2)
        else:
            self.trial(a[:j], j, a[j], extra=2)

    def run(self, until, imports=()):
        self.until = until
        try:
            self.check()
            if self.best is None:
                self.trial(greedy=True, extra=2)
                if self.root.board.did_offer_draw:
                    self.trial((e.Move.skip(),), extra=0)
            if not self.seeded:
                self.seeded = True
                self.seed_tactics()
            for genes in imports:
                self.trial(genes, extra=1)
            if not self.elite:
                for m in self.root.leaders[:5]:
                    if m.name != 'Skip':
                        self.trial((m,), greedy=True, extra=1)
                for _ in range(5):
                    self.trial(extra=2)
                self.select()
            idle = 0
            while idle < 4:
                self.check()
                before = len(self.members)
                for _ in range(12):
                    self.offspring()
                self.select()
                idle = idle + 1 if before == len(self.members) else 0
        except StopEvolution:
            pass
        return self.best


def finalists(pop, count):
    ranked = sorted(pop.members.values(), key=lambda p: p.value, reverse=True)
    pool = ranked[:110]
    selected = []
    cost = [0.0] * len(pool)
    while pool and len(selected) < count:
        i = max(range(len(pool)), key=lambda j: pool[j].value - cost[j])
        p = pool.pop(i)
        cost.pop(i)
        selected.append(p)
        c = pop.c
        for j, q in enumerate(pool):
            common = len(p.actions & q.actions)
            similar = .115 * common + .22 * (common >= 2)
            if p.board.occupied_co[c] == q.board.occupied_co[c]:
                similar += .37
            if p.board.bombarded_co[c] == q.board.bombarded_co[c]:
                similar += .13
            cost[j] += similar
    if pop.alert and selected:
        # Preserve distinct evacuation destinations even when every attack
        # with a stationary HQ has a higher static score.
        c = pop.c
        old = pop.root.board.hq & pop.root.board.occupied_co[c]
        seen = {old, selected[0].board.hq & selected[0].board.occupied_co[c]}
        insert_at = 1
        for p in ranked:
            where = p.board.hq & p.board.occupied_co[c]
            if not where or where in seen or p.status is not None:
                continue
            seen.add(where)
            if p in selected:
                selected.remove(p)
            selected.insert(insert_at, p)
            insert_at += 1
            if insert_at >= 3:
                break
    return selected[:count]


def tested_value(p, reply):
    if p.status is not None or reply is None or reply.best is None:
        return p.value
    answer = reply.best
    if answer.value >= LOCK:
        return -WIN + .01 * p.value
    if answer.value <= -WIN:
        return p.value + 8.5
    if answer.status == DRAW:
        return min(0.0, .22 * p.value)
    return .29 * p.value - .71 * (answer.value + p.penalty)


def easy_turn(board, rng, end):
    """Pick one action at a time without evaluating a future board."""
    moves = []
    side = board.turn
    while board.turn == side and not board.outcome():
        if moves and time.monotonic() >= end:
            break
        ranked = ranked_moves(board)
        move = ranked[0]
        # Keep direct captures and emergency escapes. Vary quiet moves
        # among the leading choices, without randomly passing the turn.
        if (move.capture_preference is None and
                not board.hq & board.occupied_co[side] & board.bombarded_co[not side]):
            choices = [m for m in ranked[:4] if m.name != 'Skip']
            if choices:
                move = rng.choice(choices)
        moves.append(move.uci())
        board.push(move)
    return moves


def create_bot(params, seed):
    difficulty = params.get("difficulty", "hard")
    if difficulty not in TURN_MS:
        raise ValueError("Choose easy, medium or hard")
    limit = TURN_MS[difficulty]
    history = {}

    def choose(ctx):
        start = time.monotonic()
        seconds = max(0.0, min(limit, ctx.time_left_ms) * .001)
        budget = max(0.0, min(.87 * seconds, seconds - .045))
        end = start + budget
        b = ctx.board.copy()
        prefix = []
        status = settle(b, prefix)
        fallback = next((u for u in ctx.legal_moves if 'x' in u), ctx.legal_moves[0])
        if status is not None:
            return prefix or fallback
        if budget < .012:
            if prefix:
                return prefix
            return 'skip' if 'skip' in ctx.legal_moves else fallback

        if difficulty == "easy":
            return prefix + easy_turn(b, ctx.rng, end) or fallback

        # Medium plans a complete turn. Hard reserves the rest of its
        # clock to test candidate turns against the opponent's replies.
        pop = Population(b, ctx.rng, history)
        best = pop.run(end if difficulty == "medium" else start + .455 * budget)
        if best is None:
            return prefix or fallback

        def finish(plan):
            result = prefix + [m.uci() for m in plan.genes]
            if not result or result[0] not in ctx.legal_moves:
                return prefix or fallback
            if plan.status is None:
                history[plan.key] = history.get(plan.key, 0) + 1
            return result

        if best.value >= WIN:
            return finish(best)
        if ctx.turn >= 149 and b.did_offer_draw:
            for p in pop.members.values():
                if p.status == DRAW:
                    return finish(p)
        if difficulty == "medium" or best.value >= LOCK or len(pop.members) == 1:
            return finish(best)
        count = min(10, max(4, 4 + len(pop.members) // 90))
        top = finalists(pop, count + 4)
        primary = top[:count]
        remaining = end - time.monotonic()
        if remaining < .013:
            return finish(best)
        screen_end = end - .27 * remaining
        tested = []
        shared = []
        for i, p in enumerate(primary):
            now = time.monotonic()
            if p.status is not None:
                tested.append((p, None))
                continue
            if now >= screen_end:
                break
            deadline = now + (screen_end - now) / (len(primary) - i)
            reply = Population(p.board, ctx.rng, width=10)
            reply.run(deadline, shared[-3:])
            if reply.best is not None:
                tested.append((p, reply))
                shared.append(reply.best.genes)
        if not tested:
            return finish(best)
        tested.sort(key=lambda pair: tested_value(*pair), reverse=True)

        if tested_value(*tested[0]) < -WIN / 2:
            for i, p in enumerate(top[count:]):
                now = time.monotonic()
                if now + .004 >= end:
                    break
                if p.status is not None:
                    tested.append((p, None))
                    continue
                reply = Population(p.board, ctx.rng, width=9)
                reply.run(now + (end - now) / max(1, len(top) - count - i), shared[-3:])
                if reply.best is not None:
                    tested.append((p, reply))
                    shared.append(reply.best.genes)
        else:
            challengers = [(p, r) for p, r in tested[:4] if r is not None]
            for i, (p, reply) in enumerate(challengers):
                now = time.monotonic()
                if now + .003 >= end:
                    break
                deadline = now + (end - now) / (len(challengers) - i)
                reply.run(deadline, shared[-6:])
                if reply.best is not None:
                    shared.append(reply.best.genes)
        chosen, _ = max(tested, key=lambda pair: tested_value(*pair))
        return finish(chosen)

    choose.model_id = f"ghq-gen3-b08-{difficulty}"
    return choose


def create_browser_bot(difficulty, seed):
    """Keep the same policy history and random stream for one browser game."""
    choose = create_bot({"difficulty": difficulty}, seed)
    rng = random.Random(seed)

    def play(state, turn, time_ms):
        board = e.BaseBoard.deserialize(state)
        legal = tuple(sorted(m.uci() for m in board.generate_legal_moves()))
        if board.outcome() or not legal:
            raise ValueError("Cannot play a finished game")
        ctx = SimpleNamespace(board=board, legal_moves=legal, rng=rng,
                              turn=turn, time_left_ms=time_ms)
        start = time.monotonic()
        plan = choose(ctx)
        return json.dumps({
            "state": state,
            "turnMoves": [plan] if isinstance(plan, str) else plan,
            "elapsedMs": (time.monotonic() - start) * 1000,
        })

    return play
