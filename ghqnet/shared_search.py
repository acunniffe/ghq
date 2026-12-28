"""Classical GHQ turn planner. The trainer embeds this exact module into each export.

The mobility features, selective tactical generators and mission ordering below
are adapted from run-001, generation 8, Bot 01 (source d912b35f107a073a).
They only use the existing rules and geometry. See Search for the common
iterative search and Planner for the per-seat interface.
"""
from collections import Counter
import math
import time

from ghqnet.rules import e, cpu


ENGINE_VERSION = "shared-2"
Q, I, F, P, R, T, H = e.PIECE_TYPES
B = e.BB_SQUARES
K = e.BB_REGULAR_MOVES
A = e.BB_ADJACENT_SQUARES
ARM = e.BB_ARMORED_MOVES
ALL = e.BB_ALL
HOME = (e.BB_RANK_1, e.BB_RANK_8)
NEAR = cpu.RADIUS_TWO
AREA = cpu.RADIUS_THREE
RAYS = cpu.FIRE_LINES
scan = e.scan_forward
count = int.bit_count
clock = time.monotonic
WIN = 1000000
LOCK = 24000
FIELD = (0, 0, 110, 206, 112, 291, 451, 429)
DEPOT = (0, 0, 89, 157, 324, 245, 350, 338)
DIST = tuple(tuple(e.square_distance(a, b) for b in range(64)) for a in range(64))
TRAVEL = tuple(tuple(2 * DIST[a][b] + e.square_manhattan_distance(a, b)
                     for b in range(64)) for a in range(64))
POSTS = tuple(tuple(sum(B[s] for s in range(64)
                        if s != q and DIST[s][q] <= reach and e.BB_RAYS[s][q])
                    for q in range(64)) for reach in (2, 3))
JUMPS = tuple(tuple((B[d], e.between(s, d)) for d in scan(ARM[s] & ~K[s]))
              for s in range(64))


def union(items):
    bits = 0
    for item in items:
        bits |= item
    return bits


FAN = tuple(tuple(union(RAYS[h][s]) for s in range(64)) for h in range(2))
RING = tuple(B[s] | K[s] for s in range(64))
FIRING_AREA = tuple(sum(B[s] for s in range(64)
                        if (FAN[1][s] | B[s]) & RING[q]) for q in range(64))
MAX_FIRE = tuple(tuple(union(FAN[t == H][d] | B[d] for d in scan(
    (ARM[s] if t == T else K[s]) | B[s])) for s in range(64)) for t in (R, T, H))


def cross(bb):
    return ((bb << 8) | (bb >> 8) | ((bb & ~e.BB_FILE_A) >> 1) |
            ((bb & ~e.BB_FILE_H) << 1)) & ALL


def infantry(b):
    return b.infantry | b.armored_infantry | b.airborne_infantry


def guns(b):
    return b.artillery | b.armored_artillery | b.heavy_artillery


def value(b, s):
    t = b.piece_type_at(s)
    if t == Q:
        return WIN
    if t == P and B[s] & HOME[b.color_at(s)]:
        return 422
    return FIELD[t] if t else 0


def stock(b, c):
    own = b.occupied_co[c]
    return (110 * count(own & b.infantry) + 206 * count(own & b.armored_infantry) +
            112 * count(own & b.airborne_infantry) +
            310 * count(own & b.airborne_infantry & HOME[c]) +
            291 * count(own & b.artillery) + 451 * count(own & b.armored_artillery) +
            429 * count(own & b.heavy_artillery) +
            sum(DEPOT[t] * n for t, n in b.reserves[c]))


def result(b, side):
    if not b.hq & b.occupied_co[side]:
        return -WIN
    if not b.hq & b.occupied_co[not side]:
        return WIN
    if b.did_accept_draw:
        return 0
    if not b.turn_moves and not (guns(b) & b.occupied_co[b.turn]):
        avail = ALL & ~b.occupied & ~b.bombarded_co[not b.turn]
        king = e.msb(b.hq & b.occupied_co[b.turn])
        if not (K[king] & avail or HOME[b.turn] & avail and any(b.reserves[b.turn])):
            outcome = b.copy().outcome()
            if outcome is not None:
                if outcome.winner is None:
                    return 0
                return WIN if outcome.winner == side else -WIN
    return None


def settle(b):
    moves = []
    if b.turn_moves or b.did_accept_draw:
        return ()
    c = b.turn
    for _ in range(count(b.occupied) + 1):
        if not b.hq & b.occupied_co[not c] or not b.hq & b.occupied_co[c]:
            break
        choices = list(b._find_bombardment_moves())
        if not choices:
            choices = list(b._generate_free_captures(c))
        if not choices:
            break
        q = e.msb(b.hq & b.occupied_co[c])

        def priority(m):
            s = m.capture_preference
            v = value(b, s)
            if B[s] & guns(b):
                ray = RAYS[bool(B[s] & b.heavy_artillery)][s][b.get_orientation(s)]
                v += 950 * bool(ray & B[q]) + 40 * count(ray & K[q])
            elif B[s] & infantry(b):
                v += 90 * bool(A[q] & B[s]) + 35 * bool(K[q] & B[s])
            return v + 6 * (7 - DIST[s][q]), -s

        move = max(choices, key=priority)
        b.push(move)
        moves.append(move.uci())
    return tuple(moves)


class OutOfTime(Exception):
    pass


class Force:
    """Geometric threats for one color, including routes behind friendly blockers."""

    def __init__(self, b, c):
        self.c = c
        self.own = own = b.occupied_co[c]
        self.q = e.msb(own & b.hq)
        self.k = e.msb(b.occupied_co[not c] & b.hq)
        self.foot = own & infantry(b)
        self.gun = own & guns(b)
        self.fire = b.bombarded_co[c]
        self.danger = b.bombarded_co[not c]
        self.guard = b.adjacent_infantry_squares_co[c]
        self.empty = ALL & ~b.occupied & ~self.danger
        self.home = HOME[c]
        self.reserve = b.reserves[c]
        self.used = b.turn_pieces if b.turn == c else 0
        self.air = self.foot & b.airborne_infantry & self.home & ~self.used
        self.exits = K[self.q] & self.empty
        self.steps = {}
        self.lines = {}
        self.overlap = 0
        self.stations = 0
        self.batteries = 0
        self.approaching = 0
        self.scope = 0
        self.crossfire = 0
        self.routes = []
        self.flight = 0
        self.walk = 0
        self.uncovered_walk = 0
        self.movable = B[self.q] if self.exits and not B[self.q] & self.used else 0
        masks = cpu._mobility_masks(b, c)
        covered = 0
        for s in scan(own & ~b.hq):
            bit = B[s]
            destinations = cpu._safe_destinations(b, s, c, masks)
            self.steps[s] = destinations
            if destinations and not bit & self.used:
                self.movable |= bit
            if bit & self.gun:
                heavy = bool(bit & b.heavy_artillery)
                line = RAYS[heavy][s][b.get_orientation(s)]
                self.lines[s] = line
                self.overlap |= covered & line
                covered |= line
                available = bit | destinations
                posts = available & POSTS[heavy][self.k]
                if posts and not bit & self.used:
                    self.batteries |= bit
                    self.stations |= posts
                if bit & self.used:
                    scope = line
                else:
                    scope = 0
                    for d in scan(available):
                        scope |= FAN[heavy][d]
                if scope & RING[self.k]:
                    self.approaching |= bit
                self.crossfire |= self.scope & scope
                self.scope |= scope
            elif not bit & self.used:
                if bit & self.air:
                    self.flight |= destinations
                else:
                    self.walk |= destinations
                    self.routes.append((s, destinations))
                    self.uncovered_walk |= ARM[s] if bit & b.armored_infantry else K[s]
        landing = self.home & self.empty
        self.reservists = sum(self.reserve.get_count(t) for t in (I, F, P))
        if self.reservists:
            self.uncovered_walk |= self.home
            self.walk |= landing
            for j in range(min(3, self.reservists)):
                self.routes.append((-1-j, landing))
        self.reach = self.walk | self.flight
        self.check = bool(B[self.q] & self.danger)
        self.blockers = K[self.q] & own & ~self.used & ~self.danger
        self.clearable = self.blockers & self.movable
        self.second_line = 0
        for s in scan(self.blockers & ~self.clearable):
            routes = ARM[s] if B[s] & (b.armored_infantry | b.armored_artillery) else K[s]
            if B[s] & self.air:
                routes = ALL
            self.second_line |= routes & self.movable & ~b.hq & ~self.danger
        self.exit_cost = 1 if self.exits else 2 if self.clearable else 3 if self.second_line else 4
        self.links = {}
        self.open_walk = 0
        self.open_drop = 0
        self.clearance_routes(b)

    def clearance_routes(self, b):
        # A route can need a friendly piece to vacate either its destination
        # or the intervening square of a two-step armored move.
        if b.turn == self.c and b.turn_moves >= 2:
            return
        enemy = b.occupied_co[not self.c]
        goals = cross(enemy & (guns(b) | b.hq)) & ~self.danger & ~enemy
        if not goals or not self.movable:
            return
        guard = b.adjacent_infantry_squares_co[not self.c]
        occupied_goals = goals & self.movable
        if self.reservists:
            for d in scan(occupied_goals & self.home):
                self.links[d] = self.links.get(d, 0) | B[d]
                self.open_walk |= B[d]
        for s in scan(self.foot & ~self.used):
            bit = B[s]
            air = bool(bit & self.air)
            engaged = bool(bit & guard)
            land = occupied_goals & ~bit & (ALL if air else K[s])
            if engaged:
                land &= ~guard
            for d in scan(land):
                self.links[d] = self.links.get(d, 0) | B[d]
            if air:
                self.open_drop |= land
            else:
                self.open_walk |= land
            if not bit & b.armored_infantry or not ARM[s] & goals:
                continue
            for dest, middle in JUMPS[s]:
                if not dest & goals or middle & (enemy | self.danger):
                    continue
                if engaged and middle & guard:
                    continue
                blockers = (dest | middle) & self.own
                if count(blockers) != 1 or not blockers & self.movable:
                    continue
                origin = e.msb(blockers)
                self.links[origin] = self.links.get(origin, 0) | dest
                self.open_walk |= dest

    def pair(self, slots, allow_air=False):
        first = 0
        for _, destinations in self.routes:
            hit = slots & destinations
            if hit:
                if first and count(first | hit) >= 2:
                    return True
                first |= hit
        if allow_air and first and self.flight & slots:
            return count(first | (self.flight & slots)) >= 2
        return False

    def inspect(self, b, enemy):
        gaps = cross(self.gun) & ~self.guard
        self.holes = gaps & enemy.walk
        self.drop_holes = gaps & enemy.flight
        self.hidden = gaps & enemy.open_walk & ~enemy.walk
        self.hidden_drop = gaps & enemy.open_drop & ~enemy.reach
        self.loose = cross(self.holes) & self.gun
        self.drop_risk = cross(self.drop_holes) & self.gun
        self.unmasked = cross(self.hidden) & self.gun & ~self.loose
        self.struck = self.own & self.danger
        self.invaders = AREA[self.q] & (enemy.foot | enemy.gun)
        self.breaks = 0
        self.flanked = 0
        self.chain = 0
        for g in scan(self.foot & cross(enemy.reach) & cross(cross(self.gun))):
            slots = A[g] & ~cross(self.foot & ~B[g])
            entries = slots & enemy.reach
            if not entries & cross(self.gun):
                continue
            if slots & enemy.foot or enemy.pair(slots, True):
                self.breaks |= entries
                self.flanked |= cross(entries) & self.gun
        self.flanked &= ~self.loose
        for s in scan(self.loose | self.drop_risk | self.flanked | self.unmasked):
            opened = (self.lines[s] & ~self.overlap & ~b.occupied) | B[s]
            opened &= ~self.guard & enemy.uncovered_walk
            self.chain |= cross(opened) & self.gun & ~B[s]
        self.weak = self.loose | self.drop_risk | self.flanked | self.chain | self.unmasked
        self.screens = self.holes | self.drop_holes | self.breaks | self.hidden | self.hidden_drop
        slots = A[self.q] & ~self.guard
        adjacent = count(slots & enemy.foot)
        self.breach = bool(adjacent >= 2 or adjacent and slots & (enemy.reach | enemy.open_walk) or
                           enemy.pair(slots, True))
        self.raiders = enemy.foot & (NEAR[self.q] | (AREA[self.q] & b.armored_infantry))
        potential = count(self.raiders) + bool(enemy.air & ~self.raiders)
        self.invasion = bool(self.breach or
                             (potential >= 2 and (self.raiders & K[self.q] or
                              enemy.pair(A[self.q], True) or count(self.raiders) >= 2)))
        self.ports = A[self.q] & ~self.fire
        self.refuges = self.exits & ~enemy.scope & ~enemy.guard
        self.pinch = bool(count(enemy.approaching) >= 2 and
                          (enemy.batteries or count(K[self.q] & enemy.fire) >= 2) and
                          (count(self.refuges) < 2 or B[self.q] & enemy.crossfire))
        self.bottleneck = bool((enemy.batteries or self.invasion) and self.exit_cost >= 2)
        self.alarm = bool(self.check or self.invasion or self.pinch or
                          enemy.batteries or NEAR[self.q] & enemy.foot)
        self.trapped = 0
        for s in scan(self.gun & enemy.scope):
            if count(self.steps[s]) <= 1 and not B[s] & self.danger:
                self.trapped |= B[s]
        self.rescue = self.struck & ~b.hq
        self.recover = bool(count(self.rescue) >= 2 or self.rescue & self.gun or
                            self.unmasked or self.trapped & self.weak)


def fronts(b, side):
    x, y = Force(b, side), Force(b, not side)
    x.inspect(b, y)
    y.inspect(b, x)
    return x, y


def phase_for(b, x, y, late):
    if x.check or x.breach:
        return 'relief'
    if x.invasion:
        return 'garrison'
    if x.pinch or x.bottleneck:
        return 'evacuate'
    if x.recover and not y.check:
        return 'recover'
    if x.flanked or x.chain:
        return 'regroup'
    if y.check or y.breach or x.batteries or late or count(AREA[x.k] & x.own) >= 3:
        return 'siege'
    if any(x.reserve.get_count(t) for t in (P, H, T)) and not x.invaders:
        return 'muster'
    return 'advance'


def force_score(b, x, y, late):
    score = sum(DEPOT[t] * n for t, n in x.reserve)
    on_move = b.turn == x.c
    q, k = x.q, x.k
    ring = K[q]
    defenders = count(ring & x.foot)
    exits = count(x.exits & ~y.guard)
    score += 11 * min(3, defenders) + 5 * min(3, exits)
    score -= 8 * abs((q >> 3) - (7 if x.c else 0))
    score -= 4 * min(q & 7, 7 - (q & 7))
    reserve = x.reserve.get_count(I)
    if reserve and x.home & x.empty:
        score += min(2, reserve) * (18 if late else 35)
    if x.alarm:
        score += 20 * min(3, exits) + 9 * min(2, defenders)
        score -= 22 * count(ring & y.fire)
        score -= 19 * count(NEAR[q] & y.foot)
        score -= 50 * count(A[q] & y.foot)
        if not x.exits:
            score -= 48 + 27 * (x.exit_cost - 2)
        if x.bottleneck and not x.check:
            score -= (35, 35, 65, 140, 235)[x.exit_cost]
    if x.invasion:
        guarded = x.ports & (x.guard | x.foot)
        threats = x.ports & (y.reach | y.foot | y.open_walk)
        score -= 34 * count(x.raiders)
        score -= 44 * count(threats & ~guarded)
        score -= 56 * count(x.ports & y.foot)
        score += 31 * count(A[q] & x.fire) + 16 * count(guarded)
        score += 13 * min(4, count(NEAR[q] & x.foot))
        score += 17 * min(2, count(x.refuges))
        if count(threats) >= 2 and not x.refuges:
            score -= 55
        if not x.exits and count(x.raiders) >= 2:
            score -= 85 + 40 * count(ring & y.fire)
    if x.pinch:
        pressure = 42 * count(y.approaching) + 29 * count(y.batteries)
        pressure += 52 * (not x.refuges) + 42 * bool(B[q] & y.crossfire)
        pressure += 21 * count(ring & y.fire)
        pressure -= 27 * min(3, count(x.refuges))
        score -= pressure * (0.65 if on_move else 1.0)
    if x.breach:
        score -= 165 if on_move else 475
    if x.check:
        checking = union(B[s] for s, ray in y.lines.items() if ray & B[q])
        removable = checking & (y.loose | y.drop_risk | y.flanked | y.unmasked)
        cost = 125 + 75 * (exits <= 1) + 80 * (not exits)
        cost += (0, 0, 155, 330, 1150)[x.exit_cost]
        if removable and not checking & ~removable:
            cost = min(cost, 150)
        score -= cost + 115 * max(0, count(checking) - 1)
    score += 9 * count(x.fire & ~x.own)
    score += 10 * count(x.fire & K[k]) + 7 * count(x.fire & HOME[y.c])
    score += 6 * count(x.fire & y.stations)
    score += 13 * min(3, count(x.gun & NEAR[k]))
    ready = x.batteries & ~(x.loose | x.unmasked)
    score += (69 if on_move else 47) * count(ready)
    score += 28 * max(0, count(ready) - 1)
    score += 14 * min(4, count(x.foot & AREA[k]))
    scarce = count(x.foot) + x.reservists <= 3
    if scarce and y.foot:
        score += 28 * count(x.foot) + 15 * x.reservists
        if not x.gun and count(x.foot) + x.reservists < 2:
            score -= 300
    if count(x.rescue) >= 2:
        score -= 24 * (count(x.rescue) - 1)
    for s in scan(x.own & ~b.hq):
        bit = B[s]
        t = b.piece_type_at(s)
        base = value(b, s)
        mobility = count(x.steps[s])
        advance = 28 - TRAVEL[s][k]
        nearby = K[s] & x.foot
        friendly = NEAR[s] & x.foot & ~bit
        positional = 0
        risk = 0
        if bit & x.gun:
            positional += (6 if late else 5) * advance
            positional += 3 * min(7, mobility)
            positional += 14 * min(2, count(nearby))
            positional += 9 * min(2, count(NEAR[s] & x.gun & ~bit))
            line = x.lines[s]
            positional += 9 * count(line & AREA[k])
            positional += 14 * count(line & y.gun) + 5 * count(line & y.foot)
            if bit & x.loose:
                risk = int(base * (0.30 if on_move else 0.99))
            elif bit & x.unmasked:
                risk = int(base * (0.21 if on_move else 0.77))
            elif bit & x.drop_risk:
                risk = int(base * (0.16 if on_move else 0.45))
            elif A[s] & x.hidden_drop:
                risk = int(base * (0.06 if on_move else 0.24))
            if bit & x.flanked:
                factor = 0.55 if A[s] & x.breaks & y.walk else 0.35
                risk = max(risk, int(base * factor * (0.43 if on_move else 1)))
            if bit & x.chain:
                risk = max(risk, int(base * (0.13 if on_move else 0.36)))
            if bit & x.trapped:
                risk += (23 if on_move else 48) + 25 * (not mobility)
            if DIST[s][k] <= 3 and not friendly and not (K[s] & x.gun):
                risk += 29
            if not mobility:
                risk += 15
            if not friendly and NEAR[s] & y.foot:
                risk += 24
            if scarce and x.invasion:
                positional += 24 * count(line & (x.raiders | A[q]))
            if not on_move and bit & (x.loose | x.unmasked):
                positional *= 0.45
        elif t == P and bit & x.home:
            positional += 17 if not bit & y.guard else -21
        else:
            positional += (4 if t == F or late else 3) * advance
            positional += 6 * min(3, count(nearby)) + 3 * min(6, mobility)
            if DIST[s][k] <= 2:
                positional += 36 + 17 * bool(friendly)
            if A[k] & bit:
                positional += 35
            if bit & y.guard:
                positional -= 13
            if A[s] & y.walk:
                slots = A[s] & ~cross(x.foot & ~bit)
                if ((slots & y.foot and slots & y.reach) or y.pair(slots)):
                    risk = int(base * (0.19 if on_move else 0.65))
                elif y.pair(slots, True):
                    risk = int(base * (0.08 if on_move else 0.27))
            if not friendly and DIST[s][k] <= 3 and NEAR[s] & y.foot:
                risk += 22
            if scarce:
                positional += 22 * bool(friendly) + 13 * bool(NEAR[s] & x.gun)
                if not friendly and NEAR[s] & y.foot and not NEAR[s] & x.gun:
                    risk += 32
        if bit & y.fire:
            pinned = (0.91 if not mobility else 0.48 if mobility == 1 else
                      0.32 if mobility == 2 else 0.20)
            risk = max(risk, int(base * pinned))
        score += base + positional - risk
    return score


def gun_lock(b):
    c = b.turn
    q = e.msb(b.hq & b.occupied_co[c])
    zone = RING[q]
    hostile = guns(b) & b.occupied_co[not c]
    if not B[q] & b.bombarded_co[not c] or zone & ~(hostile | b.bombarded_co[not c]):
        return False
    lines = {s: RAYS[bool(B[s] & b.heavy_artillery)][s][b.get_orientation(s)]
             for s in scan(hostile)}
    routes = []
    for s in scan(infantry(b) & b.occupied_co[c] & ~b.turn_pieces):
        if B[s] & b.airborne_infantry & HOME[c]:
            routes.append(ALL)
        elif B[s] & b.armored_infantry:
            routes.append(ARM[s])
        else:
            routes.append(K[s])
    n = sum(b.reserves[c].get_count(t) for t in (I, F, P))
    routes.extend([HOME[c]] * min(n, 3))
    seen = set()
    budget = [100]

    def can_open(active, used, left):
        key = active, used
        if key in seen:
            return False
        seen.add(key)
        budget[0] -= 1
        if budget[0] < 0:
            return True
        fire = union(lines[s] for s in scan(active))
        if not fire & B[q]:
            return True
        if not left:
            return False
        if K[q] & ~(fire | active):
            return True
        for j, reach in enumerate(routes):
            if used & (1 << j):
                continue
            for s in scan(cross(reach & ~fire & ~active) & active):
                if can_open(active ^ B[s], used | (1 << j), left - 1):
                    return True
        return False

    return not can_open(hostile, 0, 3 - b.turn_moves)


def base_evaluate(b, side):
    """Reference policy on the common scale of 100 points per infantryman."""
    late = count(b.occupied) < 12 and not any(b.reserves[0]) and not any(b.reserves[1])
    x, y = fronts(b, side)
    score = force_score(b, x, y, late) - force_score(b, y, x, late)
    if b.turn != side and y.check and gun_lock(b):
        score += LOCK
    elif b.turn == side and x.check and gun_lock(b):
        score -= LOCK
    return score


def foot_orders(b, mask):
    for m in b.generate_legal_moves(from_mask=infantry(b), to_mask=mask):
        if m.name == 'Move' or m.name == 'Reinforce' and m.unit_type in (I, F, P):
            yield m


def assault(b, deadline, allowance):
    c = b.turn
    k = e.msb(b.hq & b.occupied_co[not c])
    men = infantry(b) & b.occupied_co[c] & ~b.turn_pieces
    possible = men & (AREA[k] | (b.airborne_infantry & HOME[c]))
    already = count(A[k] & b.occupied_co[c] & infantry(b))
    reserve = 0
    if NEAR[k] & HOME[c]:
        reserve = sum(b.reserves[c].get_count(t) for t in (I, F, P))
    if count(possible) + reserve + already < 2 or not (possible or reserve):
        return ()
    budget = [allowance]
    seen = set()

    def visit(pos):
        if clock() >= deadline:
            raise OutOfTime
        if budget[0] <= 0:
            return ()
        budget[0] -= 1
        left = 3 - pos.turn_moves
        options = []
        defenders = pos.occupied_co[not c] & NEAR[k]
        mask = A[k] if left == 1 else A[k] | cross(defenders)
        for m in foot_orders(pos, mask):
            v, d = m.capture_preference, m.to_square
            if v == k:
                return (m.uci(),)
            if left == 1:
                continue
            close = bool(B[d] & A[k])
            if not close and v is None:
                if left < 3 or not (A[d] & defenders & cross(A[k])):
                    continue
            weight = 100 * close + 72 * (v is not None)
            if v is not None and B[v] & (A[k] | cross(A[k])):
                weight += 62
            if m.from_square is not None and B[m.from_square] & A[k]:
                weight -= 28
            if m.unit_type == I:
                weight += 3
            options.append((weight, m))
        options.sort(key=lambda item: -item[0])
        for _, m in options:
            if budget[0] <= 0:
                break
            child = pos.copy()
            child.push(m)
            key = (child.occupied_co[c], child.occupied_co[not c], child.turn_pieces,
                   child.armored_infantry, child.airborne_infantry, child.bombarded_co[not c])
            if key in seen:
                continue
            seen.add(key)
            tail = visit(child)
            if tail:
                return (m.uci(),) + tail
        return ()

    return visit(b)


def relocation_orders(pos, sources, destinations, q, deadline, enemy_force=None):
    """Choose an orientation for each distinct source and destination."""
    by_destination = {}
    c = pos.turn
    enemy = pos.occupied_co[not c]
    own = pos.occupied_co[c]
    guard = pos.adjacent_infantry_squares_co[c]
    hostile_guard = pos.adjacent_infantry_squares_co[not c]
    for j, m in enumerate(pos.generate_legal_moves(from_mask=sources, to_mask=destinations)):
        if not j % 16 and clock() >= deadline:
            raise OutOfTime
        s, d = m.from_square, m.to_square
        if s is None or d is None or s == d or not B[s] & sources:
            continue
        score = 0
        if m.capture_preference is not None:
            score += value(pos, m.capture_preference)
        if m.name == 'MoveAndOrient':
            ray = RAYS[bool(B[s] & pos.heavy_artillery)][d][m.orientation]
            score += 55 * count(ray & enemy) + 20 * count(ray & K[q])
            score += 240 * bool(ray & enemy & pos.hq) + 3 * count(ray)
            score += 15 * count(K[d] & own & infantry(pos))
            if enemy_force is not None:
                gaps = A[d] & ~(pos.occupied & ~B[s]) & ~guard & ~ray
                if gaps & (enemy_force.walk | enemy_force.open_walk):
                    score -= 250
                elif gaps & enemy_force.flight:
                    score -= 100
                score += 7 * count(K[d] & ~pos.occupied & ~enemy_force.scope)
        else:
            score += 8 * count(K[d] & own)
            score -= 14 * bool(B[d] & hostile_guard)
            if B[s] & pos.airborne_infantry & HOME[c] and not B[d] & HOME[c]:
                score -= 245
            if B[s] & pos.hq:
                score += 24 * count(K[d] & ~pos.occupied & ~pos.bombarded_co[not c])
                score -= 55 * count(K[d] & enemy & infantry(pos))
        score -= 15 * bool(B[d] & K[q])
        key = s, d
        if key not in by_destination or score > by_destination[key][0]:
            by_destination[key] = score, m
    return sorted(by_destination.values(), key=lambda row: -row[0])


def corridors(root, x, y, deadline, level):
    left = 3 - root.turn_moves
    q = x.q
    if left < 2 or B[q] & root.turn_pieces or not x.blockers:
        return
    if not (x.check or x.bottleneck or x.pinch or x.invasion):
        return
    if x.refuges and not x.check:
        return
    goals = sorted(scan(x.blockers), key=lambda s: (
        bool(B[s] & y.crossfire), bool(B[s] & y.scope),
        -count(K[s] & ~y.scope & ~y.own), -count(x.steps.get(s, 0))))
    produced = 0
    for goal in goals:
        if clock() >= deadline:
            raise OutOfTime
        openings = []
        if x.steps.get(goal, 0):
            for weight, m in relocation_orders(root, B[goal], x.steps[goal], q, deadline, y)[:3]:
                child = root.copy()
                child.push(m)
                openings.append((weight, child, (m.uci(),)))
        elif left >= 3:
            routes = K[goal]
            if B[goal] & (root.armored_infantry | root.armored_artillery):
                routes = ARM[goal]
            elif B[goal] & x.air:
                routes = ALL
            donors = routes & x.second_line & ~B[goal]
            if not donors:
                continue
            tried = {}
            for gain, lead in relocation_orders(root, donors, ALL, q, deadline, y):
                donor = lead.from_square
                if tried.get(donor, 0) >= 2:
                    continue
                tried[donor] = tried.get(donor, 0) + 1
                middle = root.copy()
                middle.push(lead)
                if lead.capture_preference == y.q:
                    yield middle, (lead.uci(),)
                    return
                continuations = relocation_orders(middle, B[goal], B[donor], q, deadline, y)
                if not continuations:
                    continue
                extra, second = continuations[0]
                child = middle.copy()
                child.push(second)
                openings.append((gain + extra, child, (lead.uci(), second.uci())))
                if len(openings) >= 5:
                    break
        openings.sort(key=lambda row: -row[0])
        for _, child, path in openings[:3]:
            if not child.hq & child.occupied_co[not x.c]:
                yield child, path
                return
            if child.turn != x.c:
                continue
            for m in child.generate_legal_moves(from_mask=B[q], to_mask=B[goal]):
                if m.from_square == q and m.to_square == goal:
                    end = child.copy()
                    end.push(m)
                    yield end, path + (m.uci(),)
                    produced += 1
                    break
            if produced >= (10, 5, 3)[level]:
                return


def rescue_operations(root, x, y, deadline, level):
    """Reserve actions for simultaneous rescues and open blocked retreat routes."""
    if root.turn_moves >= 2 or not x.rescue:
        return
    c = x.c
    proposals = []
    targets = sorted(scan(x.rescue), key=lambda s: (-value(root, s), count(x.steps[s])))
    # Clear a nearby square before moving an endangered, nearly immobile unit.
    for s in targets[:3]:
        if count(x.steps[s]) > 1 or B[s] & root.turn_pieces:
            continue
        donors = K[s] & x.movable & ~x.danger & ~root.hq
        if not donors:
            continue
        leads = relocation_orders(root, donors, ALL, x.q, deadline, y)
        used = {}
        for first_score, lead in leads:
            a = lead.from_square
            if used.get(a, 0) >= 2:
                continue
            used[a] = used.get(a, 0) + 1
            middle = root.copy()
            middle.push(lead)
            if lead.capture_preference == y.q:
                yield middle, (lead.uci(),)
                return
            choices = relocation_orders(middle, B[s], B[a], x.q, deadline, y)
            if not choices:
                continue
            bonus, follow = choices[0]
            child = middle.copy()
            child.push(follow)
            path = (lead.uci(), follow.uci())
            if follow.capture_preference == y.q:
                yield child, path
                return
            proposals.append((value(root, s) + first_score + bonus, child, path))
            if len(proposals) >= 7:
                break
    # Match different retreat destinations to different endangered pieces.
    # Recompute movement after every activation to account for newly free exits.
    if len(targets) >= 2:
        pool = [(0, root, ())]
        for depth in range(min(3 - root.turn_moves, len(targets))):
            children = []
            seen = set()
            for weight, pos, path in pool:
                if clock() >= deadline:
                    raise OutOfTime
                endangered = pos.occupied_co[c] & pos.bombarded_co[not c] & ~pos.hq & ~pos.turn_pieces
                if not endangered or pos.turn != c:
                    if path:
                        proposals.append((weight, pos, path))
                    continue
                choices = relocation_orders(pos, endangered, ALL, x.q, deadline, y)
                per_source = {}
                for gain, m in choices:
                    s = m.from_square
                    if per_source.get(s, 0) >= 2:
                        continue
                    per_source[s] = per_source.get(s, 0) + 1
                    child = pos.copy()
                    child.push(m)
                    seq = path + (m.uci(),)
                    if m.capture_preference == y.q:
                        yield child, seq
                        return
                    key = (child.occupied_co[c], child.occupied_co[not c], child.turn_pieces)
                    if key in seen:
                        continue
                    seen.add(key)
                    total = weight + value(pos, s) + 0.55 * gain
                    children.append((total, child, seq))
            if not children:
                break
            children.sort(key=lambda item: -item[0])
            pool = children[:(7, 3, 2)[level]]
            if depth >= 1:
                proposals.extend(pool[:3])
    proposals.sort(key=lambda item: -item[0])
    seen = set()
    for _, child, path in proposals:
        key = child._transposition_key()
        if key in seen:
            continue
        seen.add(key)
        yield child, path
        if len(seen) >= (7, 3, 2)[level]:
            return


def clearance_raids(root, x, y, deadline, level):
    """Move a blocker, then verify the newly possible capture with the engine."""
    if root.turn_moves >= 2 or not x.links:
        return
    candidates = []
    for s, goals in x.links.items():
        targets = cross(goals) & (y.gun | B[y.q])
        if not targets:
            continue
        rank = 0
        for v in scan(targets):
            if v == y.q:
                rank = max(rank, 650 if y.invasion else 60)
            else:
                rank = max(rank, value(root, v) + 220 * bool(y.lines[v] & B[x.q]))
        rank += 100 * bool(B[s] & x.struck)
        candidates.append((rank, s, goals))
    candidates.sort(key=lambda row: -row[0])
    pairs = []
    done = set()
    for _, s, goals in candidates[:(6, 3, 2)[level]]:
        if clock() >= deadline:
            raise OutOfTime
        leads = relocation_orders(root, B[s], ALL, x.q, deadline, y)
        tested = 0
        for gain, lead in leads:
            if clock() >= deadline:
                raise OutOfTime
            if B[lead.to_square] & goals and count(goals) == 1:
                continue
            middle = root.copy()
            middle.push(lead)
            if lead.capture_preference == y.q:
                yield middle, (lead.uci(),)
                return
            if goals & A[y.q] and y.invasion:
                tail = assault(middle, deadline, 8)
                if tail:
                    end = middle.copy()
                    for uci in tail:
                        end.push(e.Move.from_uci(uci))
                    yield end, (lead.uci(),) + tail
                    return
            for m in foot_orders(middle, goals):
                v = m.capture_preference
                if v is None or not B[v] & (y.gun | B[y.q]):
                    continue
                if v == y.q:
                    child = middle.copy()
                    child.push(m)
                    yield child, (lead.uci(), m.uci())
                    return
                key = (s, lead.to_square, v, m.to_square, m.from_square)
                if key in done:
                    continue
                done.add(key)
                score = value(middle, v) + 0.42 * gain
                score += 240 * bool(y.lines[v] & B[x.q]) + 90 * bool(B[v] & y.approaching)
                if m.from_square is not None and B[m.from_square] & x.air:
                    score -= 235
                child = middle.copy()
                child.push(m)
                pairs.append((score, child, (lead.uci(), m.uci()), v))
            tested += 1
            if tested >= (3, 2, 1)[level]:
                break
    pairs.sort(key=lambda row: -row[0])
    victims = {}
    delivered = 0
    for _, child, path, v in pairs:
        if victims.get(v, 0) >= (2 if level == 0 else 1):
            continue
        victims[v] = victims.get(v, 0) + 1
        yield child, path
        delivered += 1
        if delivered >= (6, 3, 2)[level]:
            return


def battery_turns(root, x, y, deadline, reply):
    c = root.turn
    k = y.q
    zone = RING[k]
    maximum = x.fire | x.own
    for s in scan(x.gun & ~root.turn_pieces):
        maximum |= MAX_FIRE[root.piece_type_at(s) - R][s]
    if any(root.reserves[c].get_count(t) for t in (R, T, H)):
        orient = 4 if c else 0
        for d in scan(HOME[c] & FIRING_AREA[k]):
            maximum |= B[d] | RAYS[1][d][orient]
    if zone & ~maximum:
        return
    width = 6 if reply else 12
    pool = [(root, ())]
    seen = set()
    finished = 0
    if root.turn_moves < 2:
        targets = union(B[s] for s, line in y.lines.items()
                        if line & (x.gun | zone | B[x.q] | x.stations))
        targets |= y.own & zone & ~B[k]
        if targets and cross(targets) & x.reach:
            leads = []
            for m in foot_orders(root, cross(targets)):
                if clock() >= deadline:
                    raise OutOfTime
                v = m.capture_preference
                if v is None or not B[v] & targets:
                    continue
                score = value(root, v) + 220 * count(y.lines.get(v, 0) & x.gun)
                score += 300 * bool(y.lines.get(v, 0) & B[x.q])
                leads.append((score, m))
            leads.sort(key=lambda row: -row[0])
            used = set()
            for _, m in leads:
                if m.capture_preference in used:
                    continue
                used.add(m.capture_preference)
                child = root.copy()
                child.push(m)
                pool.append((child, (m.uci(),)))
                if len(used) >= (2 if reply else 4):
                    break
    for _ in range(3 - root.turn_moves):
        choices = []
        for pos, path in pool:
            if clock() >= deadline:
                raise OutOfTime
            if pos.turn != c:
                continue
            friendly = pos.occupied_co[c] & guns(pos)
            lines = {s: RAYS[bool(B[s] & pos.heavy_artillery)][s][pos.get_orientation(s)]
                     for s in scan(friendly)}
            occupied = pos.occupied_co[c] & ~pos.hq
            held = {s: (occupied & ~B[s]) | union(line for t, line in lines.items() if t != s)
                    for s in lines}
            held[None] = occupied | pos.bombarded_co[c]
            before = zone & held[None]
            for j, m in enumerate(pos.generate_legal_moves(from_mask=friendly,
                                                            to_mask=FIRING_AREA[k])):
                if not j % 16 and clock() >= deadline:
                    raise OutOfTime
                s, d = m.from_square, m.to_square
                if m.name == 'MoveAndOrient':
                    t, o = pos.piece_type_at(s), m.orientation
                elif m.name == 'Reinforce' and m.unit_type in (R, T, H):
                    t, o = m.unit_type, 4 if c else 0
                else:
                    continue
                ray = RAYS[t == H][d][o]
                if not (ray | B[d]) & zone:
                    continue
                mask = zone & (held[s] | ray | B[d])
                missing = zone & ~mask
                if not missing:
                    child = pos.copy()
                    child.push(m)
                    seq = path + (m.uci(),)
                    if child.turn == c:
                        child.push(e.Move.skip())
                        seq += ('skip',)
                    key = child._transposition_key()
                    if key not in seen:
                        seen.add(key)
                        yield child, seq
                        finished += 1
                        if finished >= (6 if reply else 12):
                            return
                    continue
                if count(missing) > 3 * (2 - pos.turn_moves) or not mask & ~before:
                    continue
                score = 90 * count(mask) + 25 * bool(mask & B[k])
                score += 10 * count(ray & zone) + 4 * count(ray & pos.occupied_co[not c])
                score -= 8 * count(before & ~mask)
                score += 18 * bool(path and 'x' in path[0])
                if s is not None and s != d:
                    score += 3
                choices.append((score, mask, pos, path, m))
        if not choices:
            return
        choices.sort(key=lambda row: -row[0])
        pool = []
        per_mask = {}
        for _, mask, pos, path, m in choices:
            if len(pool) >= width:
                break
            if per_mask.get(mask, 0) >= 3:
                continue
            child = pos.copy()
            child.push(m)
            key = child._transposition_key()
            if key in seen:
                continue
            seen.add(key)
            per_mask[mask] = per_mask.get(mask, 0) + 1
            pool.append((child, path + (m.uci(),)))
        if not pool:
            return


def infantry_operations(root, x, y, deadline, level):
    if root.turn_moves >= 2 or not x.reach & cross(y.own):
        return
    c = root.turn
    first = []
    unique = set()
    for m in foot_orders(root, cross(y.own)):
        if clock() >= deadline:
            raise OutOfTime
        s, d, v = m.from_square, m.to_square, m.capture_preference
        source = B[s] if s is not None else 0
        signature = (s, d, v)
        if signature in unique:
            continue
        unique.add(signature)
        if v == y.q:
            child = root.copy()
            child.push(m)
            yield child, (m.uci(),)
            return
        if v is not None:
            rank = 140 + value(root, v) - 225 * bool(source & x.air)
            rank += 95 * bool(B[v] & y.gun)
            first.append((rank, m, 0))
            continue
        engaged = A[d] & y.foot
        if not engaged:
            continue
        partners = cross(engaged) & ~B[d]
        route = union(dest for origin, dest in x.routes if origin != s)
        if not source & x.air:
            route |= x.flight
        entries = partners & route
        if not entries:
            continue
        possible = cross(entries) & y.own
        rank = 40 + 80 * bool(possible & (root.armored_infantry | y.air))
        rank += 440 * bool(possible & y.gun) + 165 * bool(possible & B[y.q])
        rank += 135 * bool(B[d] & y.breaks) + 90 * bool(engaged & NEAR[x.q])
        rank += 50 * bool(A[d] & y.gun) - 145 * bool(source & x.air)
        first.append((rank, m, partners))
    first.sort(key=lambda row: -row[0])
    pairs = []
    pair_seen = set()
    for _, lead, partners in first[:(13, 8, 4)[level]]:
        if clock() >= deadline:
            break
        pos = root.copy()
        pos.push(lead)
        mask = cross(pos.occupied_co[not c])
        if partners:
            mask &= partners
        for m in foot_orders(pos, mask):
            v = m.capture_preference
            if v is None:
                continue
            if clock() >= deadline:
                break
            child = pos.copy()
            child.push(m)
            path = (lead.uci(), m.uci())
            if v == y.q:
                yield child, path
                return
            key = (child.occupied_co[c], child.occupied_co[not c], child.turn_pieces,
                   child.armored_infantry, child.airborne_infantry)
            if key in pair_seen:
                continue
            pair_seen.add(key)
            score = value(pos, v)
            if lead.capture_preference is not None:
                score += value(root, lead.capture_preference)
            for order in (lead, m):
                if order.from_square is not None and B[order.from_square] & x.air:
                    score -= 235
            score += 120 * bool(B[v] & y.approaching)
            score += 100 * bool(B[v] & NEAR[x.q])
            score += 75 * bool(B[v] & y.gun and partners)
            if child.turn == c and child.turn_moves == 2:
                next_guns = guns(child) & child.occupied_co[not c]
                opened = (root.bombarded_co[not c] & ~child.bombarded_co[not c]) | B[v]
                if opened & cross(next_guns) & x.uncovered_walk:
                    score += 220
            pairs.append((score, child, path))
    pairs.sort(key=lambda row: -row[0])
    distinct = set()
    delivered = 0
    for _, child, path in pairs:
        victims = y.own & ~child.occupied_co[not c]
        signature = (victims, child.turn_pieces & x.home)
        if signature in distinct and delivered >= 2:
            continue
        distinct.add(signature)
        yield child, path
        delivered += 1
        if delivered >= (7, 4, 2)[level]:
            return


PROFILES = {
    'muster': ('supply', 'supply', 'supply', 'screen', 'march', 'fire'),
    'advance': ('march', 'fire', 'screen', 'supply', 'march', 'cut'),
    'siege': ('cut', 'fire', 'march', 'screen', 'cut', 'supply'),
    'relief': ('guard', 'escape', 'fire', 'screen', 'supply', 'guard'),
    'evacuate': ('escape', 'guard', 'guard', 'escape', 'screen', 'fire'),
    'garrison': ('barrier', 'guard', 'escape', 'barrier', 'take', 'screen'),
    'regroup': ('screen', 'save', 'screen', 'take', 'fire', 'march'),
    'recover': ('save', 'screen', 'save', 'clear', 'take', 'guard'),
}
DEFENSIVE = ('relief', 'evacuate', 'garrison')


def allocation(b, x, y, phase):
    ranks = {I: 18, F: 61, P: 175, R: 38, T: 123, H: 119}
    mobile = count(b.armored_infantry & x.own)
    if phase == 'muster':
        ranks[F] = 72
        ranks[H] += 17
        ranks[T] += 17
    if phase in DEFENSIVE:
        ranks[I] = 100 if x.invasion else 78
        ranks[F] = 96
        ranks[R] = 92 if x.invasion else 76
        ranks[P] = 131
    elif phase == 'siege':
        ranks[I] = 7
        ranks[F] = 36
        ranks[R] = 20
        ranks[H] = 82
        ranks[T] = 92
    elif phase == 'recover':
        ranks[I] = 48
        ranks[F] = 88
        ranks[R] = 58
    elif mobile < 2:
        ranks[F] += 28
    if x.reserve.get_count(F) == 1 and mobile >= 2 and phase not in DEFENSIVE:
        ranks[F] -= 48
    if count(x.gun) >= 3 and x.reserve.get_count(R) == 1 and phase not in DEFENSIVE:
        ranks[R] -= 22
    if not x.gun:
        ranks[R] += 46
    if y.air:
        ranks[I] += 11
    target = x.k & 7
    inward = 1 if target < 4 else -1
    slots = {P: target + inward, H: target + 2 * inward,
             T: target + 3 * inward, F: target + 2 * inward,
             R: target + inward, I: x.q & 7}
    if phase in DEFENSIVE:
        slots[I] = slots[F] = slots[R] = x.q & 7
    elif phase == 'recover' and x.weak:
        focus = max(scan(x.weak), key=lambda s: value(b, s))
        slots[I] = slots[F] = focus & 7
    return ranks, slots


class Orders:
    def __init__(self, b, x, y, phase, deadline, priority):
        self.rows = []
        self.win = None
        self.phase = phase
        self.alarm = x.check or x.invasion or x.pinch or x.bottleneck
        self.invasion = x.invasion
        self.shot = y.check
        self.needs_screen = bool(x.weak)
        self.struck = bool(x.struck | x.flanked | x.chain | x.unmasked)
        self.multiple = count(x.rescue) >= 2
        ranks, slots = allocation(b, x, y, phase)
        k, q = x.k, x.q
        left = 3 - b.turn_moves
        critical = union(B[s] for s, line in y.lines.items() if line & B[q])
        vulnerable = x.screens
        unlock = 0
        if x.alarm and not x.exits:
            unlock = x.blockers
        elif (x.pinch or x.invasion) and not x.refuges:
            unlock = x.blockers & ~y.scope & ~y.guard
        rear = HOME[y.c]
        last = {}
        for s, line in x.lines.items():
            last[s] = (92 * count(line & y.gun) + 36 * count(line & y.foot) +
                       330 * bool(line & B[k]) + 12 * count(line & K[k]))
        reserve_threat = rear if y.reservists else 0
        keep_infantry = (x.reserve.get_count(I) <= 2 and not x.alarm and
                         count(x.foot) >= 3 and phase not in DEFENSIVE)
        scarce = count(x.foot) + x.reservists <= 3
        for j, m in enumerate(b.generate_legal_moves()):
            if not j % 16 and clock() >= deadline:
                raise OutOfTime
            if m.name in ('Skip', 'AutoCapture'):
                continue
            s, d, v = m.from_square, m.to_square, m.capture_preference
            if v == k:
                self.win = m
                return
            bit = B[d]
            source = B[s] if s is not None else 0
            t = m.unit_type if s is None else b.piece_type_at(s)
            jobs = []
            score = 0
            if s is None:
                if (t == I and keep_infantry and v is None and not A[d] & y.own and
                        not (A[d] | bit) & vulnerable):
                    continue
                jobs.append('supply')
                score = ranks[t] - 9 * abs((d & 7) - slots[t])
                if bit & K[q] and not x.alarm:
                    score -= 15
                if x.alarm and bit & NEAR[q]:
                    score += 32
                    jobs.append('guard')
                if x.pinch and bit & x.refuges:
                    score -= 145
                if x.alarm and bit & x.exits and count(x.exits) == 1:
                    score -= 155
            if s is not None and d != s:
                if source & x.danger:
                    if t != Q:
                        score += 90 + value(b, s) * 0.49
                    jobs.append('save')
                if source & x.weak:
                    score += 205 if source & x.loose else 153 if source & x.unmasked else 110
                    jobs.append('save')
                if source & x.trapped:
                    score += 65
                    jobs.append('save')
                if source & unlock and left >= 2:
                    score += 920 if x.check else 220
                    jobs.append('escape')
                if left == 3 and source & x.second_line and x.bottleneck:
                    score += 180
                    jobs.append('escape')
                if left >= 2 and s in x.links and x.links[s] & ~bit & cross(y.gun):
                    score += 62
                    jobs.append('clear')
            if v is not None:
                score += value(b, v) + 65
                jobs.append('take')
                if B[v] & critical:
                    score += 1850
                    jobs.append('escape')
                elif B[v] & (y.batteries | NEAR[q]):
                    score += 90
                    jobs.append('guard')
                if x.invasion and B[v] & x.raiders:
                    score += 195
                    jobs.append('barrier')
                if x.pinch and B[v] & y.approaching:
                    score += 230
                    jobs.append('guard')
                if B[v] & K[k]:
                    score += 55
                    jobs.append('cut')
                if y.lines.get(v, 0) & (x.gun | x.stations | x.rescue):
                    score += 135 + 90 * count(y.lines.get(v, 0) & x.rescue)
                    jobs.extend(('screen', 'save'))
            if t == Q:
                jobs.append('escape')
                score += 1600 if x.check else 370 if x.breach else 215 if x.pinch else -105
                score += 17 * count(K[d] & x.foot) + 13 * count(K[d] & x.empty)
                score -= 40 * count(A[d] & y.foot) + 23 * count(K[d] & y.fire)
                score -= 17 * count(NEAR[d] & y.gun)
                score -= 7 * abs((d >> 3) - (7 if x.c else 0))
                if self.alarm:
                    score += 28 * count(K[d] & ~y.scope & ~y.own)
                    score += 105 * bool(bit & x.refuges)
                    score -= 64 * bool(bit & y.crossfire)
                    score -= 47 * count(NEAR[d] & y.foot)
                    score -= 110 * bool(y.pair(A[d] & ~x.guard, True))
                    score += 19 * count(K[d] & ~b.occupied & ~y.fire & ~y.guard)
                if not x.alarm:
                    score -= 100
            elif t in (R, T, H):
                orient = m.orientation if s is not None else (4 if x.c else 0)
                ray = RAYS[t == H][d][orient]
                if not ray and s == d:
                    continue
                other = (x.fire & ~x.lines.get(s, 0)) | x.overlap
                new = ray & ~other
                holes = A[d] & ~(b.occupied & ~source) & ~x.guard & ~(ray | other)
                if holes & y.walk:
                    score -= 285 if left == 1 else 178
                elif holes & y.open_walk:
                    score -= 200 if left == 1 else 125
                elif holes and y.air:
                    score -= 157 if left == 1 else 92
                concealed = A[d] & y.own & y.movable & y.uncovered_walk & ~x.guard & ~(ray | other)
                if concealed:
                    score -= 100 if left == 1 else 57
                if s is not None:
                    score -= last[s]
                    progress = TRAVEL[s][k] - TRAVEL[d][k]
                    score += 10 * progress
                    if progress > 0:
                        jobs.append('march')
                    if s == d:
                        score -= 11
                    exposed = (cross(x.gun & ~source) & (x.lines[s] | source) &
                               ~(other | ray | bit | x.guard | (b.occupied & ~source)))
                    if exposed & (reserve_threat | y.uncovered_walk):
                        score -= 195
                    elif exposed and y.air:
                        score -= 80
                if new & B[k]:
                    score += 545
                    jobs.append('check')
                elif ray & B[k]:
                    score += 195
                    jobs.append('check')
                if new & y.own:
                    jobs.append('fire')
                    score += 119 * count(new & y.gun) + 51 * count(new & y.foot)
                    score += 48 * count(new & y.air) + 56 * count(new & y.batteries)
                    score += 45 * count(new & y.trapped)
                if new & K[k]:
                    jobs.append('cut')
                    score += (75 if y.check else 31) * count(new & K[k])
                if new & (y.stations | NEAR[q] | y.approaching) and x.alarm:
                    score += 63 * count(new & y.stations)
                    score += 28 * count(new & NEAR[q] & y.foot)
                    score += 60 * count(new & y.approaching)
                    jobs.append('guard')
                if x.invasion and new & (x.ports | x.raiders):
                    score += 139 * count(new & x.ports) + 70 * count(new & x.raiders)
                    jobs.append('barrier')
                if new & vulnerable:
                    score += 88 * count(new & x.holes) + 42 * count(new & x.drop_holes)
                    score += 100 * count(new & x.breaks) + 105 * count(new & x.hidden)
                    jobs.append('screen')
                if bit & POSTS[t == H][k]:
                    score += 31
                score += 7 * count(new) + 8 * count(new & AREA[k])
                score += 5 * count(new & rear) + 5 * count(K[d] & x.foot)
                score -= 5 * count(ray & x.own)
            else:
                if s is not None:
                    progress = TRAVEL[s][k] - TRAVEL[d][k]
                    score += (8 if t == F else 6) * progress
                    if progress > 0:
                        jobs.append('march')
                    if source & x.air and not bit & x.home:
                        score -= 304
                    if scarce:
                        partners = x.foot & ~source
                        score += 20 * bool(NEAR[d] & partners) - 13 * bool(NEAR[s] & partners)
                if bit & NEAR[k]:
                    score += 32
                    jobs.append('cut')
                if bit & A[k]:
                    score += 53
                if x.alarm and bit & NEAR[q]:
                    score += 31 + 31 * bool(A[d] & y.foot)
                    jobs.append('guard')
                if x.invasion:
                    before = (A[s] | source) & x.ports if s is not None else 0
                    protected = (A[d] | bit) & x.ports
                    score += 96 * count(protected & ~before) - 75 * count(before & ~protected)
                    if protected or A[d] & x.raiders:
                        jobs.append('barrier')
                if x.pinch and (A[d] & y.approaching or bit & y.stations):
                    score += 97
                    jobs.append('guard')
                shield = (A[d] | bit) & vulnerable
                if shield:
                    score += 102 * count(shield & x.holes) + 57 * count(shield & x.drop_holes)
                    score += 86 * count(shield & x.breaks) + 112 * count(shield & x.hidden)
                    jobs.append('screen')
                score += 8 * count(K[d] & x.gun) + 7 * count(K[d] & x.foot & ~source)
                if s is not None:
                    score -= 8 * count(K[s] & x.gun)
                if left >= 2 and v is None and A[d] & y.own:
                    best = 0
                    for victim in scan(A[d] & y.own):
                        spots = A[victim] & ~bit
                        partner = any(origin != s and dest & spots for origin, dest in x.routes)
                        if not partner and not source & x.air:
                            partner = bool(x.flight & spots)
                        if partner:
                            best = max(best, 320 if victim == k else value(b, victim))
                    if best:
                        jobs.append('join')
                        score += 50 + best * 0.48
                if bit & y.guard and v is None:
                    score -= 24
            adjustment = priority(b, m, x.c)
            if not math.isfinite(adjustment):
                raise ValueError("Non-finite policy priority")
            self.rows.append((score + max(-250, min(250, adjustment)), m, tuple(jobs)))
        self.rows.sort(key=lambda row: -row[0])

    def choose(self, n, remaining, defensive=False):
        if self.win is not None:
            return [self.win]
        if not self.rows:
            return [e.Move.skip()]
        if defensive:
            roles = ['escape', 'take', 'barrier', 'guard', 'screen', 'save', 'fire', 'supply']
            if self.invasion and self.phase == 'garrison':
                roles = ['barrier', 'take', 'escape', 'guard', 'screen', 'save']
            elif not self.alarm:
                roles.remove('escape')
        else:
            roles = ['best']
            if self.invasion:
                roles += ['barrier', 'take', 'escape']
            elif self.alarm:
                roles += ['escape', 'escape', 'guard']
            if self.multiple:
                roles += ['save', 'save']
            roles += ['take', 'check']
            if self.struck:
                roles += ['save']
            if self.needs_screen:
                roles += ['screen']
            if remaining >= 2:
                roles += ['join', 'clear']
            if self.shot:
                roles += ['cut']
            roles += list(PROFILES[self.phase])
            roles += ['take', 'save', 'fire', 'join', 'escape', 'guard']
        selected = []
        seen = set()
        actors = set()

        def add(row):
            m = row[1]
            key = (m.from_square, m.unit_type, m.to_square, m.capture_preference, m.orientation)
            if key in seen:
                return False
            seen.add(key)
            actors.add((m.from_square, m.unit_type))
            selected.append(m)
            return True

        for role in roles:
            if len(selected) >= n:
                break
            if role == 'escape' and not self.alarm and self.phase != 'relief':
                continue
            if role in ('join', 'clear') and remaining < 2:
                continue
            for fresh in (True, False):
                found = False
                for row in self.rows:
                    score, move, jobs = row
                    if role != 'best' and role not in jobs:
                        continue
                    if score < -65 and role not in ('escape', 'take', 'check', 'best', 'barrier', 'save'):
                        continue
                    if fresh and (move.from_square, move.unit_type) in actors:
                        continue
                    if add(row):
                        found = True
                        break
                if found:
                    break
        families = {(m.from_square, m.unit_type, m.to_square, m.capture_preference)
                    for m in selected}
        for row in self.rows:
            if len(selected) >= n:
                break
            m = row[1]
            family = (m.from_square, m.unit_type, m.to_square, m.capture_preference)
            if family not in families and add(row):
                families.add(family)
        if remaining == 1 or not selected:
            selected.append(e.Move.skip())
        return selected


def shortlist(candidates, n, side, evacuating, recovering):
    ranked = sorted(candidates, key=lambda entry: -entry[0])
    if len(ranked) <= n:
        return ranked
    chosen = ranked[:max(2, n // 3)]
    used = {item[1] for item in chosen}
    if recovering:
        # Preserve a rescue and an exchange even when siege pressure dominates
        # the ordinary positional ordering. Boards already include forced losses.
        material = [(stock(z[2], side), stock(z[2], not side), z) for z in ranked]
        for metric in (lambda entry: (entry[0], entry[2][0]),
                       lambda entry: (entry[0] - entry[1], entry[2][0])):
            item = max(material, key=metric)[2]
            if item[1] not in used and len(chosen) < n:
                chosen.append(item)
                used.add(item[1])
    if evacuating:
        locations = {item[2].hq & item[2].occupied_co[side] for item in chosen}
        for entry in ranked:
            q = entry[2].hq & entry[2].occupied_co[side]
            if q not in locations:
                chosen.append(entry)
                used.add(entry[1])
                locations.add(q)
                if len(locations) >= 6 or len(chosen) >= n:
                    break

    def signature(entry):
        _, _, b, _ = entry
        enemy = not side
        k = e.msb(b.hq & b.occupied_co[enemy])
        q = e.msb(b.hq & b.occupied_co[side])
        return (b.occupied_co[enemy], b.hq, b.occupied_co[side] & guns(b),
                b.bombarded_co[side] & (b.occupied_co[enemy] | K[k]),
                b.occupied_co[side] & infantry(b) & AREA[q])

    sigs = {signature(item) for item in chosen}
    for item in ranked:
        if len(chosen) >= n:
            break
        if item[1] in used:
            continue
        key = signature(item)
        if key not in sigs:
            chosen.append(item)
            used.add(item[1])
            sigs.add(key)
    for item in ranked:
        if len(chosen) >= n:
            break
        if item[1] not in used:
            chosen.append(item)
            used.add(item[1])
    return chosen


def _legal_plan(board, actions):
    """Replay on a fresh board. Never submit a move after a win or side change."""
    child = board.copy()
    player = child.turn
    moves = []
    for uci in actions:
        if child.turn != player or child.outcome() is not None:
            break
        move = next((m for m in child.generate_legal_moves() if m.uci() == uci), None)
        if move is None:
            raise ValueError(f"Invalid planned action {uci}")
        child.push(move)
        moves.append(uci)
    return tuple(moves), child


def _backup(board):
    """Settle compulsory actions, keep a direct win or an HQ escape before Skip."""
    child = board.copy()
    prefix = settle(child)
    if result(child, board.turn) is not None:
        return prefix
    legal = list(child.generate_legal_moves())
    for move in legal:
        if move.capture_preference is not None and child.hq & B[move.capture_preference]:
            return prefix + (move.uci(),)
    if child.hq & child.occupied_co[child.turn] & child.bombarded_co[not child.turn]:
        for move in legal:
            if move.from_square is not None and B[move.from_square] & child.hq:
                return prefix + (move.uci(), "skip")
    return prefix + ("skip",)


class BudgetReached(Exception):
    pass


class Search:
    """One decision. Caches are private to this turn, including the policy and history."""

    def __init__(self, evaluate, priority, policy, perspective, deadline, history,
                 *, node_budget=None, cache=True, exhaustive=False):
        self.evaluate = evaluate
        self.priority = priority
        self.policy = policy
        self.perspective = perspective
        self.deadline = deadline
        self.history = history.copy()
        self.node_budget = node_budget
        self.cache = cache
        self.exhaustive = exhaustive
        self.nodes = self.cache_hits = self.candidate_turns = 0
        self.scores, self.turns, self.table = {}, {}, {}

    def check(self):
        if self.node_budget is not None and self.nodes >= self.node_budget:
            raise BudgetReached
        if clock() >= self.deadline:
            raise OutOfTime

    def score(self, board, side):
        terminal = result(board, side)
        if terminal is not None:
            return terminal
        key = self.policy, side, board._transposition_key()
        if self.cache and key in self.scores:
            self.cache_hits += 1
            return self.scores[key]
        value = self.evaluate(board, side)
        if not math.isfinite(value):
            raise ValueError("Non-finite policy evaluation")
        value = max(-WIN / 4, min(WIN / 4, value))
        if self.cache:
            self.scores[key] = value
        return value

    def _generate(self, root, level):
        """Only complete turns advance the search. Forced actions consume no depth."""
        side = root.turn
        first = root.copy()
        prefix = () if self.exhaustive else settle(first)
        if result(first, side) is not None:
            yield result(first, side), prefix, first, result(first, side)
            return
        if self.exhaustive:
            yield from self._all(first, ())
            return
        x, y = fronts(first, side)
        late = count(first.occupied) < 12 and not any(first.reserves[0]) and not any(first.reserves[1])
        limits = ((11, 3, 5), (6, 2, 3), (3, 1, 2))[level]
        expanded = set()

        def extend(pos, path, depth):
            self.check()
            self.nodes += 1
            key = pos._transposition_key()
            if key in expanded:
                self.cache_hits += 1
                return
            expanded.add(key)
            if pos.turn != side or result(pos, side) is not None:
                # The opponent's mandatory actions belong to its own plan.
                # A copy resolves them for scoring here without changing the boundary.
                settled = pos.copy()
                if result(settled, side) is None:
                    settle(settled)
                terminal = result(settled, side)
                yield self.score(settled, side), prefix + path, pos, terminal
                return
            a, z = fronts(pos, side) if depth else (x, y)
            book = Orders(pos, a, z, phase_for(pos, a, z, late), self.deadline, self.priority)
            remaining = 3 - pos.turn_moves
            actions = book.choose(limits[min(depth, 2)], remaining)
            if not depth and pos.did_offer_draw:
                actions.append(e.Move.skip())
            if a.alarm and book.win is None:
                # HQ escape and elimination of the last firing gun outrank ordinary pruning.
                checkers = union(B[s] for s, line in z.lines.items() if line & B[a.q])
                saves = [m for _, m, _ in book.rows if m.from_square == a.q or
                         m.capture_preference is not None and B[m.capture_preference] == checkers]
                if remaining == 1 and a.check and saves:
                    actions = saves
                elif depth == 0:
                    actions[1:1] = [m for m in saves if m not in actions][:(5, 3, 2)[level]]
            for move in actions:
                self.check()
                child = pos.copy()
                child.push(move)
                yield from extend(child, path + (move.uci(),), depth + 1)

        # Find coordinated HQ captures before normal ordering can discard the setup.
        attack = assault(first, self.deadline, (90, 40, 14)[level])
        if attack:
            path, child = _legal_plan(first, attack)
            if result(child, side) == WIN:
                yield WIN, prefix + path, child, WIN
                return
        operations = []
        if x.check or x.bottleneck or x.pinch or x.invasion:
            operations.append(corridors)
        if level != 2 and (not x.check or y.loose or y.drop_risk or y.unmasked):
            operations.append(battery_turns)
        if x.links and (y.unmasked or y.hidden_drop or y.invasion):
            operations.append(clearance_raids)
        if x.rescue and (x.recover or count(x.rescue) >= 2):
            operations.append(rescue_operations)
        operations.append(infantry_operations)
        for operation in operations:
            for index, (pos, path) in enumerate(operation(first, x, y, self.deadline, level)):
                yield from extend(pos, path, len(path))
                if index + 1 >= (5, 2, 1)[level]:
                    break
        yield from extend(first, (), 0)

    def _all(self, board, path):
        """Reference enumeration on small positions for planner correctness tests."""
        self.check()
        self.nodes += 1
        if result(board, board.turn) is not None:
            return
        for move in board.generate_legal_moves():
            child = board.copy()
            child.push(move)
            moves = path + (move.uci(),)
            terminal = result(child, board.turn)
            if child.turn != board.turn or terminal is not None:
                yield self.score(child, board.turn), moves, child, terminal
            else:
                yield from self._all(child, moves)

    def choices(self, board, level):
        key = self.policy, board._transposition_key(), level
        if self.cache and key in self.turns:
            self.cache_hits += 1
            return self.turns[key]
        entries = []
        for item in self._generate(board, level):
            self.candidate_turns += 1
            if item[3] == WIN:
                entries = [item]
                break
            entries.append(item)
        if not entries:
            raise ValueError("Could not generate a complete turn")
        if not self.exhaustive:
            x, _ = fronts(board, board.turn)
            viable = [item for item in entries if item[3] != -WIN]
            entries = shortlist(viable or entries[:1], (10, 5, 3)[level], board.turn,
                                x.alarm, x.recover or x.rescue or x.weak)
        if self.cache:
            self.turns[key] = entries
        return entries

    def _leaf(self, board):
        child = board.copy()
        if self.exhaustive:
            automatic = [m for m in child.generate_legal_moves() if m.name == "AutoCapture"]
            if automatic:
                values = []
                for move in automatic:
                    self.check()
                    self.nodes += 1
                    next_board = child.copy()
                    next_board.push(move)
                    outcome = result(next_board, self.perspective)
                    values.append(outcome if outcome is not None else self._leaf(next_board))
                return (max if board.turn == self.perspective else min)(values)
        else:
            settle(child)
            # Extend through tactical continuations that can end the game immediately.
            if result(child, child.turn) is None:
                if assault(child, self.deadline, 12):
                    return WIN if child.turn == self.perspective else -WIN
        return self.score(child, self.perspective)

    def minimax(self, board, depth, level, alpha=-math.inf, beta=math.inf):
        self.check()
        terminal = result(board, self.perspective)
        if terminal is not None:
            return terminal
        state = board._transposition_key()
        if self.history[state] >= 3:
            return 0
        if depth == 0:
            return self._leaf(board)
        # Cache exact values only. History includes the line leading here so a
        # potential fourth occurrence cannot borrow a non-repeating result.
        key = self.policy, self.perspective, state, depth, level, frozenset(self.history.items())
        if self.cache and key in self.table:
            self.cache_hits += 1
            return self.table[key]
        maximizing = board.turn == self.perspective
        best = -math.inf if maximizing else math.inf
        lo, hi = alpha, beta
        self.history[state] += 1
        try:
            for _, _, child, _ in self.choices(board, level):
                value = self.minimax(child, depth - 1, 2, alpha, beta)
                if maximizing:
                    best = max(best, value)
                    alpha = max(alpha, best)
                else:
                    best = min(best, value)
                    beta = min(beta, best)
                if alpha >= beta:
                    break
        finally:
            self.history[state] -= 1
            if not self.history[state]:
                del self.history[state]
        if self.cache and lo < best < hi:
            self.table[key] = best
        return best

    def iteration(self, board, depth, width, previous):
        """Commit a pass only after every candidate has a comparable reply search."""
        rows = self.choices(board, width).copy()
        if previous:
            rows = [previous] + [row for row in rows if row[1] != previous[1]]
        best, chosen = -math.inf, None
        for row in rows:
            static, moves, child, terminal = row
            if terminal == WIN:
                return row
            self.check()
            if terminal is not None:
                value = terminal
            else:
                value = self.minimax(child, depth - 1, min(2, width + 1))
                if abs(value) != WIN:
                    # Break ties in favor of sound material and new positions.
                    value = 0.83 * value + 0.17 * static
                    value -= 160 * self.history[child._transposition_key()]
                    if moves[0] == "skip":
                        value -= 75
            if value > best:
                best, chosen = value, row
        return chosen


class Planner:
    """Per-game planner. The clock always overrides a fixed-node testing budget."""

    def __init__(self, evaluate, priority, policy, params):
        self.evaluate = evaluate
        self.priority = priority
        self.policy = policy
        self.history = Counter()
        self.node_budget = params.get("node_budget")
        self.depth = params.get("max_depth", 6)
        self.cache = params.get("cache", True)
        if self.node_budget is not None and (type(self.node_budget) is not int or self.node_budget < 1):
            raise ValueError("node_budget must be a positive integer")
        if type(self.depth) is not int or not 1 <= self.depth <= 10 or type(self.cache) is not bool:
            raise ValueError("Use integer max_depth 1–10 and boolean cache")
        self.model_id = ENGINE_VERSION + "/" + policy[:16]
        self.search_metrics = {}

    def __call__(self, ctx):
        started = clock()
        available = max(0, ctx.time_left_ms) / 1000
        margin = min(0.22, max(0.045, 0.16 * available))
        deadline = started + max(0, available - margin)
        board = ctx.board.copy()
        board.move_stack = []
        self.history[board._transposition_key()] += 1
        search = Search(self.evaluate, self.priority, self.policy, board.turn, deadline,
                        self.history, node_budget=self.node_budget, cache=self.cache)
        depth = 0
        termination = "depth"
        incumbent = None
        moves = _backup(board)
        schedule = [(1, 1)]
        if ENGINE_VERSION == "shared-2" and self.depth >= 2:
            schedule += [(2, 1), (2, 0)]
            schedule += [(d, 0) for d in range(3, self.depth + 1)]
        else:
            schedule.append((1, 0))
        try:
            for target, width in schedule:
                search.check()
                completed = search.iteration(board, target, width, incumbent)
                incumbent = completed
                moves = incumbent[1]
                depth = target
                if incumbent[3] == WIN:
                    termination = "win"
                    break
        except (BudgetReached, OutOfTime) as exc:
            termination = "nodes" if isinstance(exc, BudgetReached) else "deadline"
        moves, child = _legal_plan(board, moves)
        if not moves or moves[0] not in ctx.legal_moves:
            raise ValueError("No legal first action")
        if child.turn != board.turn:
            self.history[child._transposition_key()] += 1
        self.search_metrics = dict(engine=ENGINE_VERSION, policy=self.policy, nodes=search.nodes,
                                   completed_depth=depth, candidate_turns=search.candidate_turns,
                                   cache_hits=search.cache_hits, fallback=not depth,
                                   termination=termination, selective=True,
                                   elapsed_ms=round((clock() - started) * 1000, 3))
        return moves
