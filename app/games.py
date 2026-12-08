"""Игровая логика GarnyDS: девять игр для комнаты звонка.

Модуль не зависит от веб-слоя: он умеет создавать игру по её идентификатору,
применять проверенные ходы и отдавать состояние стола отдельно каждому
игроку (чужие закрытые карты наружу не попадают). Компьютерные соперники
описаны здесь же — сервер вызывает `bot_action()` для мест, занятых ботом.
"""

from __future__ import annotations

import itertools
import random
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

MAX_NAME = 24


class GameError(Exception):
    """Недопустимый ход или действие игрока."""


CARD_SUITS = ["S", "H", "D", "C"]

CARD_RANKS_36 = ["6", "7", "8", "9", "10", "J", "Q", "K", "A"]

# Полная колода нужна «Дураку» на 5–6 игроков: 36 карт на шестерых не хватает.
CARD_RANKS_52 = ["2", "3", "4", "5"] + CARD_RANKS_36

CARD_RANKS_32 = ["7", "8", "9", "10", "J", "Q", "K", "A"]

DURAK_POINTS = {"A": 11, "10": 10, "K": 4, "Q": 3, "J": 2}

# ------------------------------------------------------------- народный козёл
# Колода: 52 карты от 2 до туза плюс красный и чёрный джокеры. Всего 142 очка.
KOZEL_JOKER_RED = "RJ"

KOZEL_JOKER_BLACK = "BJ"

KOZEL_JOKERS = (KOZEL_JOKER_RED, KOZEL_JOKER_BLACK)

KOZEL_RANKS = CARD_RANKS_52

# Очки карт: джокер и туз — 11, десятка — 10, король — 4, дама — 3, валет — 2.
KOZEL_POINTS = {"A": 11, "10": 10, "K": 4, "Q": 3, "J": 2, "JOKER": 11}

# Старшинство карт: 2 < 3 < … < 10 < В < Д < К < Т.
KOZEL_WEIGHT = {
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "6": 6,
    "7": 7,
    "8": 8,
    "9": 9,
    "10": 10,
    "J": 11,
    "Q": 12,
    "K": 13,
    "A": 14,
}

KOZEL_HAND_LIMIT = 6

KOZEL_TARGET = 12

KOZEL_TOTAL_POINTS = 142

# Если открытой картой козыря оказался джокер, козырь назначается его цветом
# либо открывается следующая карта колоды — выбор задаётся опцией стола.
KOZEL_JOKER_TRUMP: Dict[str, str] = {
    "color": "Козырь — цвет джокера",
    "next": "Козырь — следующая карта",
}

KOZEL_DEFAULT_JOKER_TRUMP = "color"

KOZEL_SUIT_COLOR = {"H": "R", "D": "R", "S": "B", "C": "B"}

KOZEL_COLOR_SUITS = {"R": ("H", "D"), "B": ("S", "C")}

KOZEL_COLOR_TITLES = {"R": "красный", "B": "чёрный"}

KOZEL_TRUMP_TITLES = {
    "S": "пики",
    "H": "черви",
    "D": "бубны",
    "C": "трефы",
    "R": "красный",
    "B": "чёрный",
}

CVET_COLORS = ["R", "G", "B", "Y"]

CVET_VALUES = [
    "0",
    "1",
    "2",
    "3",
    "4",
    "5",
    "6",
    "7",
    "8",
    "9",
    "skip",
    "rev",
    "+2",
]


def _short(text: str, limit: int = MAX_NAME) -> str:
    return str(text or "").strip()[:limit]


def card_id(rank: str, suit: str) -> str:
    return "%s%s" % (rank, suit)


def split_card(card: str) -> Tuple[str, str]:
    return card[:-1], card[-1]


def build_deck(ranks: Sequence[str]) -> List[str]:
    return [card_id(rank, suit) for suit in CARD_SUITS for rank in ranks]


def card_strength_36(card: str, trump: str) -> Tuple[int, int]:
    """Старшинство карты для взятки: (козырь, вес)."""

    rank, suit = split_card(card)
    weight = CARD_RANKS_36.index(rank) + 6
    return (1 if suit == trump else 0, weight)


def kozel_deck() -> List[str]:
    """Колода народного «Козла»: 52 карты и два джокера."""

    return build_deck(KOZEL_RANKS) + list(KOZEL_JOKERS)


def kozel_is_joker(card: Any) -> bool:
    return str(card or "").strip().upper() in KOZEL_JOKERS


def kozel_suit(card: Any) -> str:
    """Масть карты; у джокера масти нет."""

    text = str(card or "").strip().upper()
    if not text or text in KOZEL_JOKERS:
        return ""
    return text[-1]


def kozel_rank(card: Any) -> str:
    """Номинал карты; оба джокера считаются одним номиналом JOKER."""

    text = str(card or "").strip().upper()
    if not text:
        return ""
    if text in KOZEL_JOKERS:
        return "JOKER"
    return text[:-1]


def kozel_suit_color(suit: Any) -> str:
    """Цвет масти: R — черви и бубны, B — пики и трефы."""

    return KOZEL_SUIT_COLOR.get(str(suit or "").strip().upper(), "")


def kozel_card_color(card: Any) -> str:
    """Цвет карты: у джокера он задан самой картой, у прочих — мастью."""

    text = str(card or "").strip().upper()
    if text == KOZEL_JOKER_RED:
        return "R"
    if text == KOZEL_JOKER_BLACK:
        return "B"
    return kozel_suit_color(kozel_suit(text))


def kozel_trump_suits(trump: Any) -> Tuple[str, ...]:
    """Масти, которые считаются козырными при текущем козыре."""

    text = str(trump or "").strip().upper()
    if text in KOZEL_COLOR_SUITS:
        return tuple(KOZEL_COLOR_SUITS[text])
    if text in CARD_SUITS:
        return (text,)
    return ()


def kozel_trump_color(trump: Any) -> str:
    text = str(trump or "").strip().upper()
    if text in KOZEL_COLOR_TITLES:
        return text
    return kozel_suit_color(text)


def kozel_trump_title(trump: Any) -> str:
    text = str(trump or "").strip().upper()
    return KOZEL_TRUMP_TITLES.get(text, text or "—")


def kozel_is_trump(card: Any, trump: Any) -> bool:
    """Козырь ли карта: джокер козырный, когда совпадает цвет."""

    if kozel_is_joker(card):
        color = kozel_card_color(card)
        return bool(color) and color == kozel_trump_color(trump)
    return kozel_suit(card) in kozel_trump_suits(trump)


def kozel_weight(card: Any) -> int:
    """Старшинство карты: 2…14, у джокера веса нет."""

    return KOZEL_WEIGHT.get(kozel_rank(card), 0)


def kozel_points(card: Any) -> int:
    """Очки карты в стопке взяток."""

    return KOZEL_POINTS.get(kozel_rank(card), 0)


def kozel_beats(card: Any, target: Any, trump: Any) -> bool:
    """Бьёт ли `card` карту `target` при текущем козыре.

    Козырный джокер — абсолютная карта, некозырный бьёт только карты своего
    цвета, обычная карта — старшую карту той же масти либо любой некозырь.
    """

    card = str(card or "").strip().upper()
    target = str(target or "").strip().upper()
    if not card or not target or card == target:
        return False
    card_joker = kozel_is_joker(card)
    target_joker = kozel_is_joker(target)
    if card_joker:
        if kozel_is_trump(card, trump):
            return True
        if target_joker or kozel_is_trump(target, trump):
            return False
        return kozel_card_color(card) == kozel_card_color(target)
    if target_joker:
        return not kozel_is_trump(target, trump) and kozel_is_trump(card, trump)
    card_trump = kozel_is_trump(card, trump)
    target_trump = kozel_is_trump(target, trump)
    if card_trump != target_trump:
        return card_trump
    if kozel_suit(card) != kozel_suit(target):
        return False
    return kozel_weight(card) > kozel_weight(target)


# ------------------------------------------------------------------ покер
POKER_RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]

POKER_RANK_VALUE = {rank: index + 2 for index, rank in enumerate(POKER_RANKS)}

POKER_CATEGORIES = [
    "старшая карта",
    "пара",
    "две пары",
    "сет",
    "стрит",
    "флеш",
    "фулл-хаус",
    "каре",
    "стрит-флеш",
]

POKER_MODE_LABELS = {
    "holdem": "Техасский холдем",
    "omaha": "Омаха",
    "draw": "5-Card Draw",
}

# Порядок мест для показа комбинаций в правилах (от слабой к сильной).
POKER_COMBO_TABLE = [
    ("Стрит-флеш", "пять карт одной масти по порядку, включая роял-флеш"),
    ("Каре", "четыре карты одного достоинства"),
    ("Фулл-хаус", "тройка плюс пара"),
    ("Флеш", "пять карт одной масти"),
    ("Стрит", "пять карт по порядку; туз может быть младшим: A-2-3-4-5"),
    ("Сет", "три карты одного достоинства"),
    ("Две пары", "две пары разных достоинств"),
    ("Пара", "две карты одного достоинства"),
    ("Старшая карта", "если нет ничего старше"),
]


def poker_rank_value(card: str) -> int:
    rank, _suit = split_card(card)
    return POKER_RANK_VALUE.get(rank, 0)


def _poker_pack(category: int, kickers: Sequence[int]) -> int:
    """Упаковывает категорию и кикеры в одно число (больше — сильнее)."""

    score = int(category)
    values = [int(item) for item in kickers][:5]
    values += [0] * (5 - len(values))
    for value in values:
        score = score * 15 + max(0, min(14, value))
    return score


def poker_category(score: int) -> int:
    return int(score) // (15 ** 5)


def poker_category_name(score: int) -> str:
    index = max(0, min(len(POKER_CATEGORIES) - 1, poker_category(score)))
    return POKER_CATEGORIES[index]


def poker_score5(cards: Sequence[str]) -> int:
    """Старшинство комбинации ровно из пяти карт (учитывает кикеры)."""

    if len(cards) != 5:
        raise GameError("Комбинация собирается ровно из пяти карт")
    values = sorted((poker_rank_value(card) for card in cards), reverse=True)
    if not all(values):
        raise GameError("Неизвестная карта в комбинации")
    suits = {split_card(card)[1] for card in cards}
    counts: Dict[int, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    groups = sorted(counts.items(), key=lambda pair: (pair[1], pair[0]), reverse=True)
    flush = len(suits) == 1
    unique = sorted(set(values), reverse=True)
    straight_high = 0
    if len(unique) == 5:
        if unique[0] - unique[4] == 4:
            straight_high = unique[0]
        elif unique == [14, 5, 4, 3, 2]:
            # «Колесо»: туз играет как единица, старшая карта стрита — пятёрка.
            straight_high = 5
    if flush and straight_high:
        return _poker_pack(8, [straight_high])
    if groups[0][1] == 4:
        return _poker_pack(7, [groups[0][0], groups[1][0]])
    if groups[0][1] == 3 and groups[1][1] == 2:
        return _poker_pack(6, [groups[0][0], groups[1][0]])
    if flush:
        return _poker_pack(5, values)
    if straight_high:
        return _poker_pack(4, [straight_high])
    if groups[0][1] == 3:
        kickers = [value for value in values if value != groups[0][0]]
        return _poker_pack(3, [groups[0][0]] + kickers)
    pairs = sorted((value for value, count in groups if count == 2), reverse=True)
    if len(pairs) == 2:
        single = [value for value in values if value not in pairs]
        return _poker_pack(2, pairs + single)
    if len(pairs) == 1:
        kickers = [value for value in values if value != pairs[0]]
        return _poker_pack(1, [pairs[0]] + kickers)
    return _poker_pack(0, values)


def poker_best_hand(
    hole: Sequence[str], board: Sequence[str], mode: str = "holdem"
) -> Tuple[int, List[str]]:
    """Сильнейшая комбинация игрока: (старшинство, пять карт)."""

    hole_cards = [str(card) for card in hole]
    board_cards = [str(card) for card in board]
    best_score = 0
    best_cards: List[str] = []
    if mode == "omaha":
        if len(hole_cards) < 2 or len(board_cards) < 3:
            return (0, [])
        # В Омахе ровно две карманные карты и ровно три общие.
        for pair in itertools.combinations(hole_cards[:4], 2):
            for trio in itertools.combinations(board_cards[:5], 3):
                combo = [pair[0], pair[1], trio[0], trio[1], trio[2]]
                score = poker_score5(combo)
                if score > best_score:
                    best_score = score
                    best_cards = combo
        return (best_score, best_cards)
    pool = hole_cards + board_cards
    if len(pool) < 5:
        return (0, [])
    for combo in itertools.combinations(pool, 5):
        score = poker_score5(list(combo))
        if score > best_score:
            best_score = score
            best_cards = list(combo)
    return (best_score, list(best_cards))


def poker_best_score(hole: Sequence[str], board: Sequence[str], mode: str = "holdem") -> int:
    return poker_best_hand(hole, board, mode)[0]


class BaseGame:
    """Общий каркас: места игроков, журнал, определение победителя."""

    game_id = "base"
    title = "Игра"
    min_players = 2
    max_players = 2
    # Три уровня компьютерных соперников: их выбирает хозяин стола.
    BOT_LEVELS: Dict[str, str] = {
        "easy": "Лёгкий",
        "medium": "Средний",
        "hard": "Сложный",
    }
    DEFAULT_BOT_LEVEL = "medium"

    def __init__(self, options: Optional[Dict[str, Any]], seats: Sequence[Dict[str, Any]]) -> None:
        self.options: Dict[str, Any] = dict(options or {})
        self.seats: List[Dict[str, Any]] = [
            {
                "id": str(seat.get("id") or ""),
                "name": _short(seat.get("name") or "Игрок"),
                "bot": bool(seat.get("bot")),
                "level": self.normalize_level(seat.get("level")),
            }
            for seat in seats
        ]
        if not (self.min_players <= len(self.seats) <= self.max_players):
            raise GameError(
                "Для игры «%s» нужно игроков: %d–%d"
                % (self.title, self.min_players, self.max_players)
            )
        self.players = len(self.seats)
        self.rng = random.Random()
        self.turn: Optional[int] = None
        self.finished = False
        self.winner: Optional[int] = None
        self.result = ""
        self.log: List[str] = []
        self.round_number = 1
        # Номер события стола. Журнал наружу отдаётся окном (6 строк) и сам
        # обрезается, поэтому его длина не годится как счётчик ходов: клиент
        # играет звуки именно по приросту этого номера.
        self.event_no = 0
        self.start()

    # ------------------------------------------------------------------ общее
    @classmethod
    def normalize_level(cls, value: Any) -> str:
        """Приводит сложность бота к одному из трёх уровней."""

        text = str(value or "").strip().lower()
        return text if text in cls.BOT_LEVELS else cls.DEFAULT_BOT_LEVEL

    def bot_level(self, seat: int) -> str:
        if 0 <= seat < self.players:
            return self.normalize_level(self.seats[seat].get("level"))
        return self.DEFAULT_BOT_LEVEL

    def bot_level_label(self, seat: int) -> str:
        return self.BOT_LEVELS.get(self.bot_level(seat), self.BOT_LEVELS["medium"])

    def set_bot_level(self, seat: int, level: Any) -> None:
        if 0 <= seat < self.players:
            self.seats[seat]["level"] = self.normalize_level(level)

    def bot_is_easy(self, seat: int) -> bool:
        return self.bot_level(seat) == "easy"

    def bot_is_hard(self, seat: int) -> bool:
        return self.bot_level(seat) == "hard"

    def name_of(self, seat: int) -> str:
        if 0 <= seat < self.players:
            return str(self.seats[seat]["name"])
        return "Игрок"

    def is_bot(self, seat: int) -> bool:
        return bool(0 <= seat < self.players and self.seats[seat]["bot"])

    def add_log(self, text: str) -> None:
        self.log.append(str(text))
        del self.log[:-12]
        self.event_no += 1

    def base_public(self, seat: Optional[int]) -> Dict[str, Any]:
        viewer = -1 if seat is None else int(seat)
        return {
            "game": self.game_id,
            "title": self.title,
            "you": viewer,
            "seats": [
                {
                    "seat": index,
                    "name": str(item["name"]),
                    "bot": bool(item["bot"]),
                    "connected": bool(item["id"]),
                    "level": str(item.get("level") or self.DEFAULT_BOT_LEVEL),
                    "levelLabel": self.BOT_LEVELS.get(
                        self.normalize_level(item.get("level")), self.BOT_LEVELS["medium"]
                    ),
                }
                for index, item in enumerate(self.seats)
            ],
            "turn": self.turn,
            "finished": self.finished,
            "winner": self.winner,
            "result": self.result,
            "log": list(self.log[-6:]),
            "events": self.event_no,
            "round": self.round_number,
            "options": dict(self.options),
        }

    def finish(self, winner: Optional[int], text: str) -> None:
        self.finished = True
        self.turn = None
        self.winner = winner
        self.result = text
        self.add_log(text)

    # ------------------------------------------------------- переопределяемое
    def start(self) -> None:
        raise NotImplementedError

    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        return self.base_public(seat)

    def act(self, seat: int, action: Dict[str, Any]) -> None:
        raise NotImplementedError

    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        return None

    def replace_with_bot(self, seat: int) -> None:
        if 0 <= seat < self.players:
            self.seats[seat]["bot"] = True
            self.seats[seat]["id"] = ""
            name = str(self.seats[seat]["name"])
            if not name.startswith("Бот"):
                name = "Бот (%s)" % name[:12]
            label = self.BOT_LEVELS[self.bot_level(seat)]
            if "[" not in name:
                name = "%s [%s]" % (name, label)
            self.seats[seat]["name"] = _short(name)

    # --------------------------------------------------------------- утилиты
    @staticmethod
    def _need_turn(seat: int, turn: Optional[int], message: str = "Сейчас не ваш ход") -> None:
        if turn is None or seat != turn:
            raise GameError(message)

    @staticmethod
    def _as_int(value: Any, name: str) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            raise GameError("Некорректный параметр: %s" % name)

    @staticmethod
    def _shuffle(cards: List[Any], rng: random.Random) -> None:
        rng.shuffle(cards)


class TicTacToe(BaseGame):
    """Крестики-нолики: классика 3×3 (три в ряд) и поле 10×10 (пять в ряд)."""

    game_id = "tictactoe"
    title = "Крестики-нолики"
    min_players = 2
    max_players = 2

    def start(self) -> None:
        size = self._as_int(self.options.get("size") or 3, "size")
        self.size = 10 if size >= 10 else 3
        self.win_len = 5 if self.size == 10 else 3
        self.cells = [0] * (self.size * self.size)
        self.line: Optional[List[int]] = None
        score = self.options.get("score") if isinstance(self.options.get("score"), dict) else {}
        wins = score.get("wins") if isinstance(score.get("wins"), list) else [0, 0]
        self.score = {
            "wins": [
                int(wins[0]) if len(wins) > 0 else 0,
                int(wins[1]) if len(wins) > 1 else 0,
            ],
            "draws": int(score.get("draws") or 0),
        }
        self.turn = 0
        self.add_log("Поле %d×%d, нужно собрать %d в ряд." % (self.size, self.size, self.win_len))

    def _mark(self, seat: Optional[int]) -> int:
        return 0 if seat is None or seat < 0 else seat + 1

    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        data = self.base_public(seat)
        data.update(
            {
                "size": self.size,
                "win": self.win_len,
                "cells": list(self.cells),
                "line": self.line,
                "score": {"wins": list(self.score["wins"]), "draws": self.score["draws"]},
                "mark": self._mark(seat),
            }
        )
        return data

    def _coord(self, index: int) -> str:
        return "%s%d" % ("ABCDEFGHIJ"[index % self.size], index // self.size + 1)

    def _run_through(self, index: int, mark: int, dr: int, dc: int) -> List[int]:
        """Непрерывный ряд одинаковых меток через index в направлении (dr, dc)."""

        size = self.size
        row, col = divmod(index, size)
        run = [index]
        r, c = row + dr, col + dc
        while 0 <= r < size and 0 <= c < size and self.cells[r * size + c] == mark:
            run.append(r * size + c)
            r += dr
            c += dc
        r, c = row - dr, col - dc
        while 0 <= r < size and 0 <= c < size and self.cells[r * size + c] == mark:
            run.insert(0, r * size + c)
            r -= dr
            c -= dc
        return run

    def _line_through(self, index: int, mark: int) -> Optional[List[int]]:
        for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
            run = self._run_through(index, mark, dr, dc)
            if len(run) >= self.win_len:
                return run
        return None

    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if self.finished:
            raise GameError("Партия завершена")
        self._need_turn(seat, self.turn)
        index = self._as_int(action.get("move"), "move")
        if not 0 <= index < len(self.cells):
            raise GameError("Клетка вне поля")
        if self.cells[index]:
            raise GameError("Клетка уже занята")
        mark = seat + 1
        self.cells[index] = mark
        self.add_log("%s → %s" % (self.name_of(seat), self._coord(index)))
        line = self._line_through(index, mark)
        if line:
            self.line = line
            self.score["wins"][seat] += 1
            self.finish(seat, "%s собрал %d в ряд и победил!" % (self.name_of(seat), self.win_len))
            return
        if all(self.cells):
            self.score["draws"] += 1
            self.finish(None, "Ничья: поле заполнено.")
            return
        self.turn = 1 - seat

    # -------------------------------------------------------------------- бот
    def _candidate_cells(self) -> List[int]:
        if self.size <= 3:
            return [index for index, cell in enumerate(self.cells) if not cell]
        near: List[int] = []
        far: List[int] = []
        for index, cell in enumerate(self.cells):
            if cell:
                continue
            row, col = divmod(index, self.size)
            neighbour = False
            for dr in (-2, -1, 0, 1, 2):
                for dc in (-2, -1, 0, 1, 2):
                    if not dr and not dc:
                        continue
                    r, c = row + dr, col + dc
                    if 0 <= r < self.size and 0 <= c < self.size and self.cells[r * self.size + c]:
                        neighbour = True
                        break
                if neighbour:
                    break
            (near if neighbour else far).append(index)
        return near or far

    def _pattern_score(self, index: int, mark: int) -> float:
        size = self.size
        row, col = divmod(index, size)
        best = 0.0
        for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
            own = 0
            enemy = 0
            for shift in range(-(self.win_len - 1), self.win_len):
                r, c = row + dr * shift, col + dc * shift
                if not (0 <= r < size and 0 <= c < size):
                    enemy += 2
                    continue
                value = self.cells[r * size + c]
                if value == mark:
                    own += 1
                elif value:
                    enemy += 1
            if not enemy:
                best = max(best, own * own + 1.0)
            elif enemy == 1:
                best = max(best, own * 0.6)
        return best

    def _winning_cell(self, mark: int) -> Optional[int]:
        for index in range(len(self.cells)):
            if self.cells[index]:
                continue
            self.cells[index] = mark
            win = bool(self._line_through(index, mark))
            self.cells[index] = 0
            if win:
                return index
        return None

    def _has_line(self, mark: int) -> bool:
        for index, value in enumerate(self.cells):
            if value == mark and self._line_through(index, mark):
                return True
        return False

    def _minimax(self, mark: int, turn_mark: int, depth: int, alpha: float, beta: float) -> float:
        """Полный перебор для поля 3×3: на сложном уровне бот не проигрывает."""

        other = 3 - mark
        if self._has_line(mark):
            return 10.0 - depth
        if self._has_line(other):
            return depth - 10.0
        empty = [index for index, value in enumerate(self.cells) if not value]
        if not empty:
            return 0.0
        if turn_mark == mark:
            best = -100.0
            for index in empty:
                self.cells[index] = turn_mark
                value = self._minimax(mark, other, depth + 1, alpha, beta)
                self.cells[index] = 0
                best = max(best, value)
                alpha = max(alpha, best)
                if alpha >= beta:
                    break
            return best
        best = 100.0
        for index in empty:
            self.cells[index] = turn_mark
            value = self._minimax(mark, other, depth + 1, alpha, beta)
            self.cells[index] = 0
            best = min(best, value)
            beta = min(beta, best)
            if alpha >= beta:
                break
        return best

    def _hard_move(self, mark: int, other: int, candidates: List[int]) -> Optional[int]:
        if self.size <= 3:
            best = candidates[0]
            best_value = -100.0
            for index in candidates:
                self.cells[index] = mark
                value = self._minimax(mark, other, 1, -100.0, 100.0)
                self.cells[index] = 0
                if value > best_value:
                    best_value = value
                    best = index
            return best
        # Поле 10×10: учитываем не только свой узор, но и лучший ответ соперника.
        ordered = sorted(
            candidates,
            key=lambda idx: self._pattern_score(idx, mark) - self._pattern_score(idx, other),
            reverse=True,
        )[:8]
        best = ordered[0]
        best_value = -1e9
        for index in ordered:
            self.cells[index] = mark
            own = self._pattern_score(index, mark)
            threat = 0.0
            replies = self._candidate_cells()[:10]
            for reply in replies:
                threat = max(threat, self._pattern_score(reply, other))
            self.cells[index] = 0
            value = own * 1.35 - threat * 0.55
            if value > best_value:
                best_value = value
                best = index
        return best

    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if self.finished or self.turn != seat:
            return None
        mark = seat + 1
        other = 2 if mark == 1 else 1
        level = self.bot_level(seat)
        empty = [index for index, value in enumerate(self.cells) if not value]
        if not empty:
            return None
        if level == "easy":
            # Лёгкий бот побеждает, если может, но блокирует лишь иногда.
            win = self._winning_cell(mark)
            if win is not None:
                return {"move": win}
            if self.rng.random() < 0.4:
                block = self._winning_cell(other)
                if block is not None:
                    return {"move": block}
            return {"move": self.rng.choice(empty)}
        for target in (mark, other):
            cell = self._winning_cell(target)
            if cell is not None:
                return {"move": cell}
        if level == "hard":
            move = self._hard_move(mark, other, empty)
            if move is not None:
                return {"move": move}
        if self.size <= 3:
            if not self.cells[4]:
                return {"move": 4}
            corners = [index for index in (0, 2, 6, 8) if not self.cells[index]]
            if corners:
                return {"move": self.rng.choice(corners)}
        candidates = self._candidate_cells()
        if not candidates:
            return None
        best = max(
            candidates,
            key=lambda idx: self._pattern_score(idx, mark) - self._pattern_score(idx, other),
        )
        return {"move": best}


class Chess(BaseGame):
    """Шахматы на python-chess: ходы в UCI, бот — перебор с оценкой материала."""

    game_id = "chess"
    title = "Шахматы"
    min_players = 2
    max_players = 2

    PIECE_VALUE = {"p": 100, "n": 320, "b": 330, "r": 500, "q": 900, "k": 0}

    def start(self) -> None:
        try:
            import chess as chesslib
        except Exception as exc:  # noqa: BLE001
            raise GameError("Модуль python-chess не установлен: %s" % exc)
        self.chess = chesslib
        self.board = chesslib.Board()
        self.last: Optional[Dict[str, str]] = None
        self.turn = 0
        self.add_log("Белые начинают. Выберите фигуру, затем клетку назначения.")

    def color_of(self, seat: int) -> bool:
        return seat == 0

    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        chess = self.chess
        board = self.board
        legal: Dict[str, List[str]] = {}
        if not self.finished:
            for move in board.legal_moves:
                src = chess.square_name(move.from_square)
                dst = chess.square_name(move.to_square)
                targets = legal.setdefault(src, [])
                if dst not in targets:
                    targets.append(dst)
        data = self.base_public(seat)
        data.update(
            {
                "fen": board.fen(),
                "legal": legal,
                "last": self.last,
                "check": board.is_check(),
                "checkSquare": self._king_square(board, board.turn) if board.is_check() else None,
                "moveNumber": board.fullmove_number,
                "yourColor": "w" if seat in (0, None) else "b",
                "captured": self._captured(board),
            }
        )
        return data

    def _king_square(self, board: Any, color: bool) -> Optional[str]:
        square = board.king(color)
        if square is None:
            return None
        return self.chess.square_name(square)

    def _captured(self, board: Any) -> Dict[str, List[str]]:
        chess = self.chess
        full = {
            "P": 8, "N": 2, "B": 2, "R": 2, "Q": 1,
            "p": 8, "n": 2, "b": 2, "r": 2, "q": 1,
        }
        current: Dict[str, int] = {}
        for square in chess.SQUARES:
            piece = board.piece_at(square)
            if piece:
                current[piece.symbol()] = current.get(piece.symbol(), 0) + 1
        lost = {"w": [], "b": []}
        for symbol, total in full.items():
            missing = total - current.get(symbol, 0)
            side = "w" if symbol.isupper() else "b"
            lost[side].extend([symbol.lower()] * max(0, missing))
        return lost

    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if self.finished:
            raise GameError("Партия завершена")
        self._need_turn(seat, self.turn)
        source = str(action.get("from") or "").lower()
        target = str(action.get("to") or "").lower()
        promotion = str(action.get("promotion") or "q").lower()
        if not source or not target:
            raise GameError("Нужны клетки from и to")
        uci = source + target + (promotion if promotion in "qrbn" else "q")
        move = None
        for candidate in self.board.legal_moves:
            if candidate.uci() == uci:
                move = candidate
                break
        if move is None:
            for candidate in self.board.legal_moves:
                if candidate.uci()[:4] == uci[:4]:
                    move = candidate
                    break
        if move is None:
            raise GameError("Такой ход невозможен")
        notation = self.board.san(move)
        self.board.push(move)
        self.last = {"from": source, "to": target, "uci": move.uci()}
        self.add_log("%s: %s" % (self.name_of(seat), notation))
        self._update_status(seat)

    def _update_status(self, mover: int) -> None:
        board = self.board
        if board.is_checkmate():
            self.finish(mover, "Мат! %s побеждает." % self.name_of(mover))
            return
        if board.is_stalemate():
            self.finish(None, "Пат — ничья.")
            return
        if board.is_insufficient_material():
            self.finish(None, "Недостаточно материала — ничья.")
            return
        if board.is_seventyfive_moves():
            self.finish(None, "Правило 75 ходов — ничья.")
            return
        if board.is_fivefold_repetition():
            self.finish(None, "Пятикратное повторение — ничья.")
            return
        self.turn = 1 - mover
        if board.is_check():
            self.add_log("Шах %s!" % self.name_of(self.turn))

    # -------------------------------------------------------------------- бот
    def _move_order(self, board: Any, move: Any) -> float:
        score = 0.0
        if board.is_capture(move):
            score += 10.0
            victim = board.piece_at(move.to_square)
            if victim:
                score += self.PIECE_VALUE[victim.symbol().lower()] / 100.0
        if move.promotion:
            score += 9.0
        if board.gives_check(move):
            score += 1.5
        return score

    def _evaluate(self, board: Any) -> int:
        chess = self.chess
        total = 0
        for square, piece in board.piece_map().items():
            value = self.PIECE_VALUE[piece.symbol().lower()]
            file_index = chess.square_file(square)
            rank_index = chess.square_rank(square)
            center = (3.5 - abs(3.5 - file_index)) + (3.5 - abs(3.5 - rank_index))
            bonus = int(center * 3)
            if piece.color:
                total += value + bonus
            else:
                total -= value + bonus
        return total

    def _leaf_value(self, board: Any) -> int:
        score = self._evaluate(board)
        return score if board.turn else -score

    def _search(self, board: Any, depth: int, alpha: int, beta: int) -> int:
        self._nodes += 1
        if self._nodes > self.node_limit or time.monotonic() > self.deadline:
            return self._leaf_value(board)
        if depth <= 0 or board.is_game_over(claim_draw=False):
            return self._leaf_value(board)
        moves = list(board.legal_moves)
        moves.sort(key=lambda move: self._move_order(board, move), reverse=True)
        best = -200000
        for move in moves:
            board.push(move)
            value = -self._search(board, depth - 1, -beta, -alpha)
            board.pop()
            if value > best:
                best = value
            if best > alpha:
                alpha = best
            if alpha >= beta:
                break
        return best

    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if self.finished or self.turn != seat:
            return None
        chess = self.chess
        board = self.board.copy(stack=False)
        moves = list(board.legal_moves)
        if not moves:
            return None
        level = self.bot_level(seat)
        if level == "easy":
            # Лёгкий бот иногда берёт случайный ход, но взятия предпочитает.
            if self.rng.random() < 0.45:
                move = self.rng.choice(moves)
                action = {
                    "from": chess.square_name(move.from_square),
                    "to": chess.square_name(move.to_square),
                }
                if move.promotion:
                    action["promotion"] = chess.piece_symbol(move.promotion)
                return action
            self._nodes = 0
            self.node_limit = 600
            self.deadline = time.monotonic() + 0.4
            depth = 1
        elif level == "hard":
            self._nodes = 0
            self.node_limit = 22000
            self.deadline = time.monotonic() + 1.7
            depth = 3 if len(board.piece_map()) > 14 else 4
        else:
            self._nodes = 0
            self.node_limit = 9000
            self.deadline = time.monotonic() + 1.1
            depth = 2 if len(board.piece_map()) > 14 else 3
        best_move = moves[0]
        best_value = -200000
        noise = 0.0 if level == "hard" else (26.0 if level == "easy" else 8.0)
        for move in sorted(moves, key=lambda item: self._move_order(board, item), reverse=True):
            board.push(move)
            value = -self._search(board, depth - 1, -200000, 200000)
            board.pop()
            if noise:
                value += self.rng.random() * noise
            if value > best_value:
                best_value = value
                best_move = move
            if time.monotonic() > self.deadline + 0.6:
                break
        action = {
            "from": chess.square_name(best_move.from_square),
            "to": chess.square_name(best_move.to_square),
        }
        if best_move.promotion:
            action["promotion"] = chess.piece_symbol(best_move.promotion)
        return action


CH_DIAGONALS = ((-1, -1), (-1, 1), (1, -1), (1, 1))


class Checkers(BaseGame):
    """Русские шашки: обязательное взятие, цепочки, дамки ходят на любое расстояние."""

    game_id = "checkers"
    title = "Шашки"
    min_players = 2
    max_players = 2

    def start(self) -> None:
        board = [0] * 64
        for index in range(64):
            row, col = divmod(index, 8)
            if (row + col) % 2 != 1:
                continue
            if row <= 2:
                board[index] = -1
            elif row >= 5:
                board[index] = 1
        self.board = board
        self.turn = 0
        self.quiet_moves = 0
        self.add_log("Белые внизу. Взятие обязательно, бить можно в любую сторону.")

    # ------------------------------------------------------------ генерация
    def _own(self, index: int, seat: int) -> bool:
        value = self.board[index]
        return value > 0 if seat == 0 else value < 0

    def _enemy(self, index: int, piece: int) -> bool:
        value = self.board[index]
        return (value < 0) if piece > 0 else (value > 0)

    @staticmethod
    def _promote_for(piece: int, index: int) -> int:
        row = index // 8
        if piece == 1 and row == 0:
            return 2
        if piece == -1 and row == 7:
            return -2
        return piece

    def _jumps(self, pos: int, piece: int, blocked: set) -> List[Tuple[int, int]]:
        row, col = divmod(pos, 8)
        jumps: List[Tuple[int, int]] = []
        for dr, dc in CH_DIAGONALS:
            if abs(piece) == 2:
                r, c = row + dr, col + dc
                victim = None
                while 0 <= r < 8 and 0 <= c < 8:
                    index = r * 8 + c
                    if self.board[index]:
                        if index not in blocked and self._enemy(index, piece):
                            victim = index
                        break
                    r += dr
                    c += dc
                if victim is None:
                    continue
                vr, vc = divmod(victim, 8)
                r, c = vr + dr, vc + dc
                while 0 <= r < 8 and 0 <= c < 8:
                    landing = r * 8 + c
                    if landing in blocked or self.board[landing]:
                        break
                    jumps.append((victim, landing))
                    r += dr
                    c += dc
            else:
                r, c = row + dr, col + dc
                if not (0 <= r < 8 and 0 <= c < 8):
                    continue
                victim = r * 8 + c
                if victim in blocked or not self._enemy(victim, piece):
                    continue
                r2, c2 = r + dr, c + dc
                if not (0 <= r2 < 8 and 0 <= c2 < 8):
                    continue
                landing = r2 * 8 + c2
                if landing in blocked or self.board[landing]:
                    continue
                jumps.append((victim, landing))
        return jumps

    def _grow(self, start: int, pos: int, piece: int, path: List[int], captured: List[int], out: List[Dict[str, Any]]) -> None:
        blocked = set(captured) | set(path)
        jumps = self._jumps(pos, piece, blocked)
        if not jumps:
            if captured:
                out.append(
                    {
                        "from": start,
                        "to": pos,
                        "path": list(path),
                        "captured": list(captured),
                    }
                )
            return
        for victim, landing in jumps:
            next_piece = self._promote_for(piece, landing) if abs(piece) == 1 else piece
            self._grow(
                start,
                landing,
                next_piece,
                path + [landing],
                captured + [victim],
                out,
            )

    def _captures(self, seat: int) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        for index in range(64):
            if self._own(index, seat):
                self._grow(index, index, self.board[index], [index], [], found)
        return found

    def _simple(self, seat: int) -> List[Dict[str, Any]]:
        forward = -1 if seat == 0 else 1
        found: List[Dict[str, Any]] = []
        for index in range(64):
            value = self.board[index]
            if not self._own(index, seat):
                continue
            row, col = divmod(index, 8)
            if abs(value) == 2:
                for dr, dc in CH_DIAGONALS:
                    r, c = row + dr, col + dc
                    while 0 <= r < 8 and 0 <= c < 8:
                        landing = r * 8 + c
                        if self.board[landing]:
                            break
                        found.append({"from": index, "to": landing, "path": [index, landing], "captured": []})
                        r += dr
                        c += dc
            else:
                for dc in (-1, 1):
                    r, c = row + forward, col + dc
                    if 0 <= r < 8 and 0 <= c < 8 and not self.board[r * 8 + c]:
                        landing = r * 8 + c
                        found.append({"from": index, "to": landing, "path": [index, landing], "captured": []})
        return found

    def _legal(self, seat: int) -> List[Dict[str, Any]]:
        captures = self._captures(seat)
        return captures if captures else self._simple(seat)

    def _counts(self) -> List[Dict[str, int]]:
        white = {"men": 0, "kings": 0}
        black = {"men": 0, "kings": 0}
        for value in self.board:
            if value == 1:
                white["men"] += 1
            elif value == 2:
                white["kings"] += 1
            elif value == -1:
                black["men"] += 1
            elif value == -2:
                black["kings"] += 1
        return [white, black]

    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        viewer = -1 if seat is None else seat
        legal = [] if self.finished or viewer < 0 else self._legal(viewer)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for move in legal:
            grouped.setdefault(str(move["from"]), []).append(
                {
                    "to": move["to"],
                    "path": move["path"],
                    "capture": bool(move["captured"]),
                    "count": len(move["captured"]),
                }
            )
        data = self.base_public(seat)
        data.update(
            {
                "board": list(self.board),
                "flip": viewer == 1,
                "moves": grouped,
                "mustCapture": any(move["captured"] for move in legal),
                "counts": self._counts(),
            }
        )
        return data

    def _apply(self, move: Dict[str, Any]) -> int:
        source = int(move["from"])
        target = int(move["to"])
        piece = self.board[source]
        self.board[source] = 0
        for index in move.get("captured") or []:
            self.board[int(index)] = 0
        promoted = self._promote_for(piece, target)
        self.board[target] = promoted
        return promoted

    @staticmethod
    def _square_name(index: int) -> str:
        row, col = divmod(index, 8)
        return "%s%d" % ("abcdefgh"[col], 8 - row)

    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if self.finished:
            raise GameError("Партия завершена")
        self._need_turn(seat, self.turn)
        source = self._as_int(action.get("from"), "from")
        target = self._as_int(action.get("to"), "to")
        legal = self._legal(seat)
        choices = [move for move in legal if move["from"] == source and move["to"] == target]
        if not choices:
            raise GameError("Так ходить нельзя")
        choices.sort(key=lambda move: len(move["captured"]), reverse=True)
        move = choices[0]
        before = self.board[source]
        after = self._apply(move)
        if move["captured"]:
            self.quiet_moves = 0
            self.add_log(
                "%s: %s → %s, взято %d"
                % (
                    self.name_of(seat),
                    self._square_name(source),
                    self._square_name(target),
                    len(move["captured"]),
                )
            )
        else:
            self.quiet_moves += 1
            self.add_log(
                "%s: %s → %s" % (self.name_of(seat), self._square_name(source), self._square_name(target))
            )
        if abs(before) == 1 and abs(after) == 2:
            self.add_log("%s получил дамку." % self.name_of(seat))
        opponent = 1 - seat
        if not self._legal(opponent):
            self.finish(seat, "%s побеждает: у соперника нет ходов." % self.name_of(seat))
            return
        if self.quiet_moves >= 60:
            self.finish(None, "Ничья: 60 полуходов без взятий.")
            return
        self.turn = opponent

    # -------------------------------------------------------------------- бот
    def _bot_scores(self, seat: int, legal: List[Dict[str, Any]]) -> List[float]:
        scores: List[float] = []
        saved = list(self.board)
        forward = -1 if seat == 0 else 1
        for move in legal:
            self.board = list(saved)
            piece = self.board[move["from"]]
            after = self._apply(move)
            gain = len(move["captured"]) * 14.0
            if abs(piece) == 1 and abs(after) == 2:
                gain += 6.0
            row = move["to"] // 8
            advance = (7 - row) if seat == 0 else row
            gain += advance * 0.4
            if abs(after) == 2:
                gain += 2.0
            reply = self._captures(1 - seat)
            danger = max((len(item["captured"]) for item in reply), default=0)
            gain -= danger * 11.0
            scores.append(gain)
        self.board = saved
        return scores

    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if self.finished or self.turn != seat:
            return None
        legal = self._legal(seat)
        if not legal:
            return None
        level = self.bot_level(seat)
        if level == "easy":
            # Лёгкий бот берёт взятие не всегда, обычный ход выбирает случайно.
            captures = [move for move in legal if move["captured"]]
            if captures and self.rng.random() < 0.6:
                pick = self.rng.choice(captures)
                return {"from": pick["from"], "to": pick["to"]}
            pick = self.rng.choice(legal)
            return {"from": pick["from"], "to": pick["to"]}
        scores = self._bot_scores(seat, legal)
        if level == "hard":
            # Сложный бот не шумит и сильнее наказывает за открытые шашки.
            enemy_captures = self._captures(1 - seat)
            worst = max((len(item["captured"]) for item in enemy_captures), default=0)
            best_index = max(range(len(legal)), key=lambda idx: scores[idx] - worst * 0.6)
        else:
            best_index = max(range(len(legal)), key=lambda idx: scores[idx] + self.rng.random() * 0.5)
        move = legal[best_index]
        return {"from": move["from"], "to": move["to"]}


class Backgammon(BaseGame):
    """Нарды: длинные (без выбивания) и короткие (с баром и выбиванием)."""

    game_id = "backgammon"
    title = "Нарды"
    min_players = 2
    max_players = 2
    CHECKERS = 15
    POINTS = 24
    HOME_LENGTH = 6

    def start(self) -> None:
        variant = str(self.options.get("variant") or "long").lower()
        self.variant = "short" if variant == "short" else "long"
        self.points: List[int] = [0] * self.POINTS
        if self.variant == "long":
            # Длинные нарды: по 15 шашек в «голове», движение в одну сторону.
            self.points[0] = self.CHECKERS
            self.points[12] = -self.CHECKERS
        else:
            # Короткие нарды: классическая расстановка 2-5-3-5.
            self.points[23] = 2
            self.points[12] = 5
            self.points[7] = 3
            self.points[5] = 5
            self.points[0] = -2
            self.points[11] = -5
            self.points[16] = -3
            self.points[18] = -5
        self.bar = [0, 0]
        self.off = [0, 0]
        self.dice: List[int] = []
        self.rolled: List[int] = []
        self.doubles = False
        self.head_used = [0, 0]
        self.first_roll = True
        self.turn = 0
        self.add_log(
            "Длинные нарды: без выбивания, шашки идут в одну сторону."
            if self.variant == "long"
            else "Короткие нарды: выбивание, бар и ввод шашек."
        )
        self._begin_turn(first=True)

    # ---------------------------------------------- маршруты и координаты
    def _route(self, seat: int) -> Tuple[int, int]:
        """Стартовый пункт маршрута и шаг по индексам доски."""
        if self.variant == "long":
            return (0, 1) if seat == 0 else (12, 1)
        return (23, -1) if seat == 0 else (0, 1)

    def _step(self, seat: int, index: int) -> int:
        """Сколько пунктов маршрута пройдено от старта (0–23)."""
        start, direction = self._route(seat)
        return ((int(index) - start) * direction) % self.POINTS

    def _index(self, seat: int, step: int) -> int:
        start, direction = self._route(seat)
        return (start + direction * int(step)) % self.POINTS

    def _head(self, seat: int) -> int:
        return self._route(seat)[0]

    def _distance(self, seat: int, index: int) -> int:
        return self.POINTS - self._step(seat, index)

    def _in_home(self, seat: int, index: int) -> bool:
        return self._step(seat, index) >= self.POINTS - self.HOME_LENGTH

    def _entry(self, seat: int, die: int) -> int:
        return self._index(seat, int(die) - 1)

    def _home_points(self, seat: int) -> List[int]:
        return [
            self._index(seat, step)
            for step in range(self.POINTS - self.HOME_LENGTH, self.POINTS)
        ]

    def _route_points(self, seat: int) -> List[int]:
        return [self._index(seat, step) for step in range(self.POINTS)]

    # -------------------------------------------------------------- правила
    def _own(self, seat: int, value: Any) -> bool:
        number = int(value)
        return number > 0 if seat == 0 else number < 0

    def _own_count(self, seat: int, points: Sequence[int], index: int) -> int:
        value = int(points[index])
        return abs(value) if self._own(seat, value) else 0

    def _can_land(self, seat: int, points: Sequence[int], target: int) -> bool:
        """Свои шашки на пункте не мешают — их всегда можно накрыть."""
        value = int(points[target])
        if value == 0 or self._own(seat, value):
            return True
        if self.variant == "long":
            return False
        return abs(value) == 1

    def _all_home(self, seat: int, points: Sequence[int], bar: Sequence[int]) -> bool:
        if bar[seat]:
            return False
        for index in range(self.POINTS):
            if self._own(seat, points[index]) and not self._in_home(seat, index):
                return False
        return True

    def _own_behind(self, seat: int, points: Sequence[int], index: int) -> bool:
        """Есть ли свои шашки, которым до дома ещё дальше — сброс с избытком запрещён."""
        step = self._step(seat, index)
        for other in range(self.POINTS):
            if other == index:
                continue
            if self._own(seat, points[other]) and self._step(seat, other) < step:
                return True
        return False

    def _wall_forbidden(self, seat: int, points: Sequence[int]) -> bool:
        """Запрет «забора» из 6 своих шашек подряд (только длинные нарды)."""
        if self.variant != "long":
            return False
        opponent = 1 - seat
        order = self._route_points(seat)
        flags = [1 if self._own(seat, points[index]) else 0 for index in order]
        window = self.HOME_LENGTH
        for begin in range(0, self.POINTS - window + 1):
            if not all(flags[begin:begin + window]):
                continue
            last = self._step(opponent, order[begin + window - 1])
            ahead = False
            for index in range(self.POINTS):
                if not self._own(opponent, points[index]):
                    continue
                if self._step(opponent, index) - last > 0:
                    ahead = True
                    break
            if not ahead:
                return True
        return False

    def _head_limit(self, seat: int) -> int:
        """Сколько шашек можно снять с головы за один ход."""
        if self.variant != "long":
            return self.CHECKERS
        if self.first_roll and self.doubles and self.rolled and self.rolled[0] in (3, 4, 6):
            return 2
        return 1

    # ------------------------------------------------------------- генерация
    def _legal_for(
        self,
        seat: int,
        state: Tuple[List[int], List[int], List[int]],
        die: int,
        head_count: int,
    ) -> List[Dict[str, int]]:
        """Все допустимые ходы одной шашкой для заданного состояния доски."""
        points, bar, off = state
        die = int(die)
        head = self._head(seat)
        limit = self._head_limit(seat)
        found: Dict[Tuple[int, int], Dict[str, int]] = {}
        if bar[seat]:
            target = self._entry(seat, die)
            if self._can_land(seat, points, target):
                found[(-1, target)] = {"from": -1, "to": target, "die": die}
            return list(found.values())
        bear_ready = self._all_home(seat, points, bar)
        for index in range(self.POINTS):
            if not self._own(seat, points[index]):
                continue
            if index == head and head_count >= limit:
                continue
            step = self._step(seat, index)
            if step + die >= self.POINTS:
                if not bear_ready:
                    continue
                if step + die > self.POINTS and self._own_behind(seat, points, index):
                    continue
                found[(index, self.POINTS)] = {"from": index, "to": self.POINTS, "die": die}
                continue
            target = self._index(seat, step + die)
            if not self._can_land(seat, points, target):
                continue
            found[(index, target)] = {"from": index, "to": target, "die": die}
        moves: List[Dict[str, int]] = []
        for move in found.values():
            if self.variant == "long":
                after = self._apply_state(seat, state, move)
                if self._wall_forbidden(seat, after[0]):
                    continue
            moves.append(move)
        return moves

    def _apply_state(
        self,
        seat: int,
        state: Tuple[List[int], List[int], List[int]],
        move: Dict[str, int],
    ) -> Tuple[List[int], List[int], List[int]]:
        """Возвращает новое состояние доски после хода (без изменения игры)."""
        points = list(state[0])
        bar = list(state[1])
        off = list(state[2])
        source = int(move["from"])
        target = int(move["to"])
        if source == -1:
            bar[seat] = max(0, bar[seat] - 1)
        else:
            points[source] += -1 if seat == 0 else 1
        if target >= self.POINTS:
            off[seat] += 1
            return (points, bar, off)
        value = int(points[target])
        if seat == 0:
            if value < 0:
                bar[1] += 1
                points[target] = 1
            else:
                points[target] = value + 1
        else:
            if value > 0:
                bar[0] += 1
                points[target] = -1
            else:
                points[target] = value - 1
        return (points, bar, off)

    def _best_usage(
        self,
        seat: int,
        state: Tuple[List[int], List[int], List[int]],
        dice: Sequence[int],
        head_count: int,
        cache: Dict[Any, int],
    ) -> int:
        """Сколько кубиков удаётся использовать в лучшей последовательности."""
        key = (
            tuple(state[0]),
            tuple(state[1]),
            tuple(state[2]),
            tuple(sorted(dice)),
            int(head_count),
        )
        if key in cache:
            return cache[key]
        best = 0
        for die in sorted(set(dice)):
            for move in self._legal_for(seat, state, die, head_count):
                rest = list(dice)
                rest.remove(die)
                after = self._apply_state(seat, state, move)
                used = head_count + (1 if int(move["from"]) == self._head(seat) else 0)
                score = 1 + self._best_usage(seat, after, rest, used, cache)
                if score > best:
                    best = score
                if best >= len(dice):
                    cache[key] = best
                    return best
        cache[key] = best
        return best

    def _moves(self, seat: int) -> List[Dict[str, int]]:
        """Допустимые первые ходы с учётом правила «обязательного максимума»."""
        if self.finished:
            return []
        dice = list(self.dice)
        if not dice:
            return []
        state = (self.points, self.bar, self.off)
        head_count = self.head_used[seat]
        cache: Dict[Any, int] = {}
        options: List[Tuple[Dict[str, int], int, int]] = []
        for die in sorted(set(dice)):
            for move in self._legal_for(seat, state, die, head_count):
                rest = list(dice)
                rest.remove(die)
                after = self._apply_state(seat, state, move)
                used = head_count + (1 if int(move["from"]) == self._head(seat) else 0)
                depth = 1 + self._best_usage(seat, after, rest, used, cache)
                options.append((move, die, depth))
        if not options:
            return []
        best = max(item[2] for item in options)
        only_big = best <= 1 and len(set(dice)) > 1
        biggest = max(dice)
        result: List[Dict[str, int]] = []
        seen: set = set()
        for move, die, depth in options:
            if depth < best:
                continue
            if only_big and die != biggest:
                continue
            key = (int(move["from"]), int(move["to"]))
            if key in seen:
                continue
            seen.add(key)
            result.append(move)
        return result

    def _roll(self) -> List[int]:
        first = self.rng.randint(1, 6)
        second = self.rng.randint(1, 6)
        self.doubles = first == second
        if self.doubles:
            return [first] * 4
        return [first, second]

    # ------------------------------------------------------------------ ходы
    def _begin_turn(self, first: bool = False) -> None:
        if self.finished:
            return
        self.head_used = [0, 0]
        self.dice = []
        self.rolled = []
        for _ in range(6):
            rolled = self._roll()
            self.rolled = list(rolled)
            self.dice = list(rolled)
            if self._moves(self.turn):
                return
            self.add_log(
                "%s: ходов нет — очередь переходит к %s."
                % (self.name_of(self.turn), self.name_of(1 - self.turn))
            )
            self.turn = 1 - self.turn
            self.head_used = [0, 0]
        self.add_log("Кубики выпали без ходов, попробуйте ещё раз.")

    def _end_turn(self) -> None:
        self.first_roll = False
        self.turn = 1 - self.turn
        self._begin_turn()

    @staticmethod
    def _point_name(index: int) -> str:
        if index >= 24:
            return "дом"
        if index == -1:
            return "бар"
        return str(index + 1)

    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if self.finished:
            raise GameError("Партия завершена")
        self._need_turn(seat, self.turn)
        if not self.dice:
            raise GameError("Бросок ещё не сделан")
        if action.get("pass") or action.get("skip"):
            if self._moves(seat):
                raise GameError("Есть доступные ходы — их нужно использовать")
            self._end_turn()
            return
        source = self._as_int(action.get("from"), "from")
        target = self._as_int(action.get("to"), "to")
        candidates = [
            item
            for item in self._moves(seat)
            if int(item["from"]) == source and int(item["to"]) == target
        ]
        if not candidates:
            raise GameError("Такой ход недоступен")
        move = sorted(candidates, key=lambda item: -int(item["die"]))[0]
        bar_before = self.bar[0] + self.bar[1]
        after = self._apply_state(seat, (self.points, self.bar, self.off), move)
        self.points, self.bar, self.off = after[0], after[1], after[2]
        self.dice.remove(int(move["die"]))
        if source == self._head(seat):
            self.head_used[seat] += 1
        self.first_roll = False
        text = "%s: %s → %s (кубик %d)" % (
            self.name_of(seat),
            self._point_name(source),
            self._point_name(target),
            int(move["die"]),
        )
        if self.bar[0] + self.bar[1] > bar_before:
            text += ", шашка соперника выбита на бар"
        elif target >= self.POINTS:
            text += ", шашка выведена"
        self.add_log(text)
        if self.off[seat] >= self.CHECKERS:
            self.finish(seat, "%s вывел все шашки и победил!" % self.name_of(seat))
            return
        if not self._moves(seat):
            self.add_log("%s: ходов больше нет — очередь переходит." % self.name_of(seat))
            self._end_turn()

    # ------------------------------------------------------------------ вид
    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        viewer = -1 if seat is None else int(seat)
        active = viewer >= 0 and self.turn == viewer and not self.finished
        moves = self._moves(viewer) if active else []
        used: List[int] = []
        rest = list(self.dice)
        for value in self.rolled:
            if value in rest:
                rest.remove(value)
            else:
                used.append(int(value))
        data = self.base_public(seat)
        data.update(
            {
                "variant": self.variant,
                "points": list(self.points),
                "bar": list(self.bar),
                "off": list(self.off),
                "dice": list(self.dice),
                "rolled": list(self.rolled),
                "usedDice": used,
                "doubles": bool(self.doubles),
                "head": self._head(viewer) if viewer >= 0 else 0,
                "headUsed": int(self.head_used[viewer]) if viewer >= 0 else 0,
                "headLimit": self._head_limit(viewer) if viewer >= 0 else 1,
                "firstRoll": bool(self.first_roll),
                "flip": viewer == 1,
                "home": self._home_points(viewer) if viewer >= 0 else self._home_points(0),
                "barMine": int(self.bar[viewer]) if viewer >= 0 else 0,
                "barTheirs": int(self.bar[1 - viewer]) if viewer >= 0 else 0,
                "moves": [
                    {"from": int(item["from"]), "to": int(item["to"]), "die": int(item["die"])}
                    for item in moves
                ],
                "target": self.CHECKERS,
                "canPass": bool(active and not moves),
                "needEntry": bool(viewer >= 0 and self.bar[viewer] > 0),
                "hint": self._hint(viewer, moves) if viewer >= 0 else "",
            }
        )
        return data

    def _hint(self, seat: int, moves: Sequence[Dict[str, int]]) -> str:
        if self.finished:
            return "Партия завершена."
        if self.turn != seat:
            if self.turn is None:
                return "Партия завершена."
            return "Ход %s — подождите." % self.name_of(self.turn)
        if self.bar[seat]:
            return "Шашка на баре: введите её, выбрав пункт в доме соперника."
        if not moves:
            return "Ходов нет — очередь переходит автоматически."
        if any(int(item["to"]) >= self.POINTS for item in moves):
            return "Сброс в дом доступен: выберите шашку и нажмите «Сбросить в дом»."
        if self.variant == "long" and self.head_used[seat] >= self._head_limit(seat):
            return "С головы уже снята шашка — двигайте шашки по доске."
        return "Выберите шашку, затем подсвеченный пункт."

    # -------------------------------------------------------------------- бот
    def _blot_risk(self, seat: int, points: Sequence[int], target: int) -> int:
        if self.variant == "long" or target >= self.POINTS:
            return 0
        opponent = 1 - seat
        risk = 0
        for index in range(self.POINTS):
            if not self._own(opponent, points[index]):
                continue
            distance = (self._step(opponent, target) - self._step(opponent, index)) % self.POINTS
            if 1 <= distance <= 6:
                risk += 1
        return risk

    def _score_state(
        self,
        seat: int,
        state: Tuple[List[int], List[int], List[int]],
    ) -> float:
        points, bar, off = state
        opponent = 1 - seat
        score = float(off[seat]) * 20.0 - float(off[opponent]) * 16.0
        score -= float(bar[seat]) * 18.0
        score += float(bar[opponent]) * 14.0
        for index in range(self.POINTS):
            value = int(points[index])
            if self._own(seat, value):
                count = abs(value)
                progress = self._step(seat, index)
                score += 0.4 + progress * 0.06
                if count >= 2:
                    score += 1.8
                else:
                    score -= self._blot_risk(seat, points, index) * 2.6
                if self._in_home(seat, index):
                    score += 1.4
            elif self._own(opponent, value):
                count = abs(value)
                score -= 0.3 + self._step(opponent, index) * 0.04
                if count == 1 and self.variant == "short":
                    score += 1.2
        return score

    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if self.finished or self.turn != seat:
            return None
        moves = self._moves(seat)
        if not moves:
            return None
        level = self.bot_level(seat)
        if level == "easy":
            # Лёгкий бот часто ошибается: берёт случайный из доступных ходов.
            if self.rng.random() < 0.35:
                pick = self.rng.choice(moves)
                return {"from": int(pick["from"]), "to": int(pick["to"])}
        state = (self.points, self.bar, self.off)
        best_move = moves[0]
        best_score = -1e18
        noise = 0.0 if level == "hard" else (1.4 if level == "easy" else 0.35)
        for move in moves:
            after = self._apply_state(seat, state, move)
            score = self._score_state(seat, after)
            score += int(move["die"]) * 0.03
            if noise:
                score += self.rng.random() * noise
            if int(move["to"]) >= self.POINTS:
                score += 6.0
            if int(move["from"]) == -1:
                score += 3.0
            if level == "hard":
                # Сложный бот дороже ценит безопасные пункты и дом.
                target = int(move["to"])
                if target < self.POINTS:
                    if not self._blot_risk(seat, after[0], target):
                        score += 2.5
                    if self._in_home(seat, target) and abs(int(after[0][target])) >= 2:
                        score += 1.5
            if score > best_score:
                best_score = score
                best_move = move
        return {"from": int(best_move["from"]), "to": int(best_move["to"])}


BS_FLEET = [4, 3, 3, 2, 2, 2, 1, 1, 1, 1]


def _bs_neighbours(index: int, diagonal: bool = True) -> List[int]:
    row, col = divmod(index, 10)
    result: List[int] = []
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if not dr and not dc:
                continue
            if not diagonal and dr and dc:
                continue
            r, c = row + dr, col + dc
            if 0 <= r < 10 and 0 <= c < 10:
                result.append(r * 10 + c)
    return result


class Battleship(BaseGame):
    """Морской бой: авто- или ручная расстановка, выстрелы, добивание ботом."""

    game_id = "battleship"
    title = "Морской бой"
    min_players = 2
    max_players = 2

    def start(self) -> None:
        self.phase = "place"
        self.ready = [False, False]
        self.ships: List[Optional[List[List[int]]]] = [None, None]
        self.shots_from: List[Dict[int, str]] = [{}, {}]
        self.shots_on: List[Dict[int, str]] = [{}, {}]
        self.sunk: List[List[List[int]]] = [[], []]
        self._ai_queue: Dict[int, List[int]] = {0: [], 1: []}
        self.turn = None
        self.add_log("Расставьте флот: 1×4, 2×3, 3×2, 4×1. Корабли не касаются даже углами.")
        for seat in range(self.players):
            if self.is_bot(seat):
                self.ships[seat] = self._auto_fleet()
                self.ready[seat] = True
        if all(self.ready):
            self._begin_fight()

    # ---------------------------------------------------------- расстановка
    def _touched(self, occupied: set, index: int) -> bool:
        return any(neighbour in occupied for neighbour in _bs_neighbours(index))

    def _auto_fleet(self) -> List[List[int]]:
        for _ in range(60):
            occupied: set = set()
            ships: List[List[int]] = []
            ok = True
            for size in BS_FLEET:
                placed = False
                for _attempt in range(400):
                    horizontal = self.rng.random() < 0.5
                    row = self.rng.randrange(10)
                    col = self.rng.randrange(10)
                    if horizontal:
                        if col + size > 10:
                            continue
                        cells = [row * 10 + col + step for step in range(size)]
                    else:
                        if row + size > 10:
                            continue
                        cells = [(row + step) * 10 + col for step in range(size)]
                    if any(cell in occupied for cell in cells):
                        continue
                    if any(self._touched(occupied, cell) for cell in cells):
                        continue
                    occupied.update(cells)
                    ships.append(cells)
                    placed = True
                    break
                if not placed:
                    ok = False
                    break
            if ok:
                return ships
        raise GameError("Не удалось расставить корабли")

    def _validate_ships(self, raw: Any) -> List[List[int]]:
        if not isinstance(raw, list) or len(raw) != len(BS_FLEET):
            raise GameError("Нужно ровно 10 кораблей")
        ships: List[List[int]] = []
        sizes: List[int] = []
        occupied: set = set()
        for item in raw:
            if not isinstance(item, list):
                raise GameError("Корабль — это список клеток")
            try:
                cells = [int(cell) for cell in item]
            except (TypeError, ValueError):
                raise GameError("Некорректные клетки корабля")
            if any(not 0 <= cell < 100 for cell in cells):
                raise GameError("Клетка вне поля")
            if len(set(cells)) != len(cells):
                raise GameError("Клетки корабля повторяются")
            if any(cell in occupied for cell in cells):
                raise GameError("Корабли пересекаются")
            rows = {cell // 10 for cell in cells}
            cols = {cell % 10 for cell in cells}
            if len(rows) > 1 and len(cols) > 1:
                raise GameError("Корабль должен быть прямым")
            ordered = sorted(cells)
            if len(rows) == 1:
                if ordered[-1] - ordered[0] != len(ordered) - 1:
                    raise GameError("Клетки корабля должны идти подряд")
            elif ordered[-1] // 10 - ordered[0] // 10 != len(ordered) - 1:
                raise GameError("Клетки корабля должны идти подряд")
            occupied.update(ordered)
            ships.append(ordered)
            sizes.append(len(ordered))
        if sorted(sizes, reverse=True) != sorted(BS_FLEET, reverse=True):
            raise GameError("Состав флота неверный")
        for ship in ships:
            ship_set = set(ship)
            for cell in ship:
                for neighbour in _bs_neighbours(cell):
                    if neighbour in occupied and neighbour not in ship_set:
                        raise GameError("Корабли не должны касаться друг друга")
        return ships

    def _begin_fight(self) -> None:
        self.phase = "fight"
        self.turn = 0
        self.add_log("Флот готов. Стреляет %s." % self.name_of(0))

    def _remaining(self, seat: int) -> int:
        ships = self.ships[seat] or []
        shots = self.shots_from[1 - seat]
        return sum(1 for ship in ships if not all(cell in shots for cell in ship))

    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if self.finished:
            raise GameError("Партия завершена")
        if self.phase == "place":
            if self.ready[seat]:
                raise GameError("Флот уже расставлен")
            if action.get("auto"):
                self.ships[seat] = self._auto_fleet()
            elif "ships" in action:
                self.ships[seat] = self._validate_ships(action.get("ships"))
            else:
                raise GameError("Нужна расстановка или авто-флот")
            self.ready[seat] = True
            self.add_log("%s расставил флот." % self.name_of(seat))
            if all(self.ready):
                self._begin_fight()
            return
        self._need_turn(seat, self.turn)
        cell = self._as_int(action.get("cell"), "cell")
        if not 0 <= cell < 100:
            raise GameError("Клетка вне поля")
        if cell in self.shots_from[seat]:
            raise GameError("В эту клетку уже стреляли")
        opponent = 1 - seat
        ships = self.ships[opponent] or []
        target = next((ship for ship in ships if cell in ship), None)
        if target is None:
            self.shots_from[seat][cell] = "miss"
            self.shots_on[opponent][cell] = "miss"
            self._ai_queue[seat] = [item for item in self._ai_queue[seat] if item != cell]
            self.add_log("%s: %s — мимо." % (self.name_of(seat), self._bs_name(cell)))
            self.turn = opponent
            return
        self.shots_from[seat][cell] = "hit"
        self.shots_on[opponent][cell] = "hit"
        for neighbour in _bs_neighbours(cell, diagonal=False):
            if neighbour not in self.shots_from[seat]:
                self._ai_queue[seat].append(neighbour)
        if all(member in self.shots_from[seat] for member in target):
            for member in target:
                self.shots_from[seat][member] = "sunk"
                self.shots_on[opponent][member] = "sunk"
            self.sunk[seat].append(list(target))
            ring = {neighbour for member in target for neighbour in _bs_neighbours(member)}
            self._ai_queue[seat] = [item for item in self._ai_queue[seat] if item not in ring]
            self.add_log(
                "%s: %s — потоплен %d-палубный!" % (self.name_of(seat), self._bs_name(cell), len(target))
            )
        else:
            self.add_log("%s: %s — попал!" % (self.name_of(seat), self._bs_name(cell)))
        if self._remaining(opponent) == 0:
            self.phase = "over"
            self.finish(seat, "%s потопил весь флот соперника!" % self.name_of(seat))

    @staticmethod
    def _bs_name(cell: int) -> str:
        row, col = divmod(cell, 10)
        return "%s%d" % ("АБВГДЕЖЗИК"[col], row + 1)

    # ------------------------------------------------------------------ вид
    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        viewer = -1 if seat is None else seat
        own_ships = self.ships[viewer] if viewer >= 0 else None
        incoming = self.shots_on[viewer] if viewer >= 0 else {}
        outgoing = self.shots_from[viewer] if viewer >= 0 else {}
        data = self.base_public(seat)
        data.update(
            {
                "phase": self.phase,
                "ready": list(self.ready),
                "myShips": [list(ship) for ship in (own_ships or [])],
                "myShots": {str(key): value for key, value in incoming.items()},
                "enemyShots": {str(key): value for key, value in outgoing.items()},
                "sunkEnemy": [list(ship) for ship in (self.sunk[viewer] if viewer >= 0 else [])],
                "alive": [self._remaining(0), self._remaining(1)],
                "fleet": list(BS_FLEET),
                "turn": self.turn,
            }
        )
        return data

    # -------------------------------------------------------------------- бот
    def _bs_alive_lengths(self, seat: int) -> List[int]:
        """Длины ещё не потопленных кораблей соперника (для оценки вероятностей)."""

        lengths = list(BS_FLEET)
        for ship in self.sunk[seat]:
            size = len(ship)
            if size in lengths:
                lengths.remove(size)
        return lengths

    def _bs_placement_weight(self, seat: int, cell: int) -> float:
        shots = self.shots_from[seat]
        if cell in shots:
            return -1.0
        row, col = divmod(cell, 10)
        weight = 0.0
        for size in self._bs_alive_lengths(seat):
            for step in range(size):
                start = col - step
                if 0 <= start and start + size <= 10:
                    spot = 0.0
                    fits = True
                    for offset in range(size):
                        mark = shots.get(row * 10 + start + offset)
                        if mark is None:
                            spot += 1.0
                        elif mark == "hit":
                            spot += 2.0
                        else:
                            fits = False
                            break
                    if fits:
                        weight += 3.0 + spot
                start = row - step
                if 0 <= start and start + size <= 10:
                    spot = 0.0
                    fits = True
                    for offset in range(size):
                        mark = shots.get((start + offset) * 10 + col)
                        if mark is None:
                            spot += 1.0
                        elif mark == "hit":
                            spot += 2.0
                        else:
                            fits = False
                            break
                    if fits:
                        weight += 3.0 + spot
        return weight

    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if self.finished:
            return None
        if self.phase == "place":
            if not self.ready[seat]:
                return {"auto": True}
            return None
        if self.turn != seat:
            return None
        level = self.bot_level(seat)
        shots = self.shots_from[seat]
        free = [cell for cell in range(100) if cell not in shots]
        if not free:
            return None
        if level == "easy":
            # Лёгкий бот стреляет почти наугад и редко добивает корабль.
            queue = self._ai_queue.get(seat) or []
            if queue and self.rng.random() < 0.35:
                for cell in queue:
                    if cell not in shots:
                        return {"cell": cell}
            return {"cell": self.rng.choice(free)}
        queue = self._ai_queue.get(seat) or []
        while queue:
            cell = queue.pop(0)
            if cell not in shots:
                return {"cell": cell}
        if level == "hard":
            # Сложный бот считает вероятность размещения оставшихся кораблей.
            best_cell = free[0]
            best_weight = -1.0
            for cell in free:
                weight = self._bs_placement_weight(seat, cell)
                if weight > best_weight:
                    best_weight = weight
                    best_cell = cell
            return {"cell": best_cell}
        parity = [
            cell
            for cell in free
            if (cell // 10 + cell % 10) % 2 == 0
        ]
        candidates = parity or free
        return {"cell": self.rng.choice(candidates)}


class Durak(BaseGame):
    """Дурак подкидной и переводной: 2–4 игрока на 36 картах, 5–6 на 52, добор до шести."""

    game_id = "durak"
    title = "Дурак"
    min_players = 2
    max_players = 6
    HAND_SIZE = 6
    # Лимит карт в одном отбое: первый отбой партии и все последующие.
    BOUT_FIRST = 5
    BOUT_NEXT = 6
    # Страховка от бесконечной переброски карт, когда колода уже пуста.
    MAX_ROUNDS = 200

    @property
    def ranks(self) -> List[str]:
        """Достоинства колоды: 36 карт на 2–4 игроков, 52 — на 5–6."""

        return CARD_RANKS_52 if self.players > 4 else CARD_RANKS_36

    def start(self) -> None:
        self.mode = "transfer" if str(self.options.get("mode") or "") == "transfer" else "podkidnoy"
        deck = build_deck(self.ranks)
        self.rng.shuffle(deck)
        self.hands: List[List[str]] = [[] for _ in range(self.players)]
        self.table: List[Dict[str, Optional[str]]] = []
        self.discard = 0
        self.out: List[int] = []
        self.rounds_done = 0
        self.defender_cards = self.HAND_SIZE
        # Каждому по шесть закрытых карт; раздача идёт с верха колоды.
        for _ in range(self.HAND_SIZE):
            for seat in range(self.players):
                if deck:
                    self.hands[seat].append(deck.pop(0))
        # Козырь — следующая карта после раздачи, она лежит В САМОМ НИЗУ
        # оставшейся колоды и никому не попадает в руку при раздаче.
        self.deck = deck
        self.trump_card = self.deck[-1] if self.deck else self.hands[0][0]
        self.trump = split_card(self.trump_card)[1]
        # Право первого хода — у младшего козыря на руках.
        self.attacker = self._lowest_trump_seat()
        self.defender = self._next_active(self.attacker)
        if self.defender is None:
            self.defender = self.attacker
        self.turn = self.attacker
        self.add_log(
            "Козырь %s (внизу колоды), карт в колоде %d. Первым ходит %s."
            % (self.trump_card, len(self.deck), self.name_of(self.attacker))
        )
        self._start_round(self.attacker, first=True)

    # ------------------------------------------------------------- служебное
    def _active(self) -> List[int]:
        return [seat for seat in range(self.players) if seat not in self.out]

    def _next_active(self, seat: int, skip: Iterable[int] = ()) -> Optional[int]:
        skip_set = set(skip)
        for step in range(1, self.players + 1):
            candidate = (seat + step) % self.players
            if candidate in self.out or candidate in skip_set:
                continue
            return candidate
        return None

    def _clear(self) -> None:
        self.table = []

    def _lowest_trump_seat(self) -> int:
        """Место игрока с самым младшим козырем (иначе — случайное место)."""

        best: Optional[Tuple[int, int]] = None
        for seat in range(self.players):
            for card in self.hands[seat]:
                if split_card(card)[1] != self.trump:
                    continue
                weight = self.ranks.index(split_card(card)[0])
                if best is None or weight < best[0]:
                    best = (weight, seat)
        if best is not None:
            return best[1]
        return self.rng.randrange(self.players)

    def _start_round(self, attacker: int, first: bool = False) -> None:
        active = self._active()
        if len(active) <= 1:
            self._finish_game()
            return
        if attacker in self.out:
            nxt = self._next_active(attacker)
            if nxt is None:
                self._finish_game()
                return
            attacker = nxt
        self.attacker = attacker
        defender = self._next_active(attacker)
        if defender is None:
            self._finish_game()
            return
        self.defender = defender
        self.turn = attacker
        # Лимит подкидывания считается по руке защищающегося на начало хода.
        self.defender_cards = len(self.hands[defender])
        self._clear()

    def _finish_game(self) -> None:
        active = self._active()
        if not active:
            self.finish(None, "Ничья: карты закончились у всех.")
            return
        if len(active) == 1:
            loser = active[0]
            self.result = "%s остался с картами — он и дурак!" % self.name_of(loser)
            self.finished = True
            self.turn = None
            self.winner = None
            self.add_log(self.result)
            return
        self.finish(None, "Игра остановлена.")

    def _finish_by_cards(self) -> None:
        """Завершает затянувшуюся партию: дурак — игрок с самой большой рукой."""

        active = self._active()
        if len(active) <= 1:
            self._finish_game()
            return
        biggest = max(len(self.hands[seat]) for seat in active)
        losers = [seat for seat in active if len(self.hands[seat]) == biggest]
        if len(losers) == 1:
            self.result = "%s остался с наибольшим числом карт — он и дурак!" % self.name_of(
                losers[0]
            )
        else:
            self.result = "Ничья: карты переброшены, победителя нет."
        self.finished = True
        self.turn = None
        self.winner = None
        self.add_log(self.result)

    def _beats(self, attack: str, defend: str, trump: str) -> bool:
        attack_rank, attack_suit = split_card(attack)
        defend_rank, defend_suit = split_card(defend)
        if defend_suit == trump and attack_suit != trump:
            return True
        if defend_suit != attack_suit:
            return False
        return self.ranks.index(defend_rank) > self.ranks.index(attack_rank)

    def _sort_hand(self, seat: int) -> None:
        order = {suit: index for index, suit in enumerate(CARD_SUITS)}
        self.hands[seat].sort(
            key=lambda card: (
                1 if split_card(card)[1] == self.trump else 0,
                order.get(split_card(card)[1], 0),
                self.ranks.index(split_card(card)[0]),
            )
        )

    def _draw_to_six(self, order: List[int]) -> None:
        for seat in order:
            if seat in self.out:
                continue
            while len(self.hands[seat]) < self.HAND_SIZE and self.deck:
                self.hands[seat].append(self.deck.pop(0))
            self._sort_hand(seat)

    def _undefended(self) -> List[int]:
        return [index for index, pair in enumerate(self.table) if not pair.get("defend")]

    def _pass_turn_after_cover(self) -> None:
        """После отбоя ход возвращается атакующему; без карт у него — «бито»."""

        if self._undefended():
            self.turn = self.defender
            return
        self.turn = self.attacker
        if not self.hands[self.attacker]:
            self.add_log(
                "%s отбился, атакующему нечем подкидывать — бито." % self.name_of(self.defender)
            )
            self._finish_round(took=False)

    def _table_ranks(self) -> List[str]:
        ranks = []
        for pair in self.table:
            ranks.append(split_card(str(pair["attack"]))[0])
            if pair.get("defend"):
                ranks.append(split_card(str(pair["defend"]))[0])
        return ranks

    def _max_pairs(self) -> int:
        """Сколько карт максимум может быть на столе за один отбой."""

        bout_limit = self.BOUT_FIRST if self.rounds_done == 0 else self.BOUT_NEXT
        limit = min(bout_limit, self.defender_cards)
        return max(1, limit)

    def _hand(self, seat: int) -> List[str]:
        return self.hands[seat]

    def _take_from_hand(self, seat: int, card: str) -> None:
        if card not in self.hands[seat]:
            raise GameError("Этой карты нет в руке")
        self.hands[seat].remove(card)

    # ------------------------------------------------------------------ ходы
    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if self.finished:
            raise GameError("Игра завершена")
        self._need_turn(seat, self.turn, "Сейчас ходит другой игрок")
        card = str(action.get("play") or "").upper()
        if card:
            if action.get("transfer"):
                self._transfer(seat, card)
            elif seat == self.attacker:
                self._attack(seat, card)
            elif seat == self.defender:
                self._defend(seat, card)
            else:
                raise GameError("Вы не участвуете в этом коне")
            return
        if action.get("take"):
            if seat != self.defender:
                raise GameError("Взять может только защищающийся")
            if not self.table:
                raise GameError("На столе нет карт")
            self._finish_round(took=True)
            return
        if action.get("pass"):
            if seat != self.attacker:
                raise GameError("Бито объявляет атакующий")
            if self._undefended():
                raise GameError("Есть неотбитые карты")
            if not self.table:
                raise GameError("Сначала подкиньте карту")
            self._finish_round(took=False)
            return
        raise GameError("Неизвестное действие")

    def _attack(self, seat: int, card: str) -> None:
        if card not in self.hands[seat]:
            raise GameError("Этой карты нет в руке")
        if self.table and len(self.table) >= self._max_pairs():
            raise GameError("Больше подкидывать нельзя")
        if self.table:
            rank = split_card(card)[0]
            if rank not in self._table_ranks():
                raise GameError("Подкидывать можно только карты тех же достоинств")
        self.hands[seat].remove(card)
        self.table.append({"attack": card, "defend": None})
        if len(self.table) == 1:
            self.add_log("%s ходит %s" % (self.name_of(seat), card))
        else:
            self.add_log("%s подкидывает %s" % (self.name_of(seat), card))
        self.turn = self.defender

    def _defend(self, seat: int, card: str) -> None:
        undefended = self._undefended()
        if not undefended:
            raise GameError("Отбиваться не нужно")
        if card not in self.hands[seat]:
            raise GameError("Этой карты нет в руке")
        pair = self.table[undefended[0]]
        attack = str(pair["attack"])
        if not self._beats(attack, card, self.trump):
            raise GameError("%s не кроет %s" % (card, attack))
        self.hands[seat].remove(card)
        pair["defend"] = card
        self.add_log("%s кроет %s → %s" % (self.name_of(seat), attack, card))
        # Пока на столе остались неотбитые карты, ход остаётся у защищающегося.
        self._pass_turn_after_cover()

    def _transfer_info(self, seat: int) -> Dict[str, Any]:
        """Правила перевода для места seat: можно ли, какой картой и на кого.

        Ключи ответа:
          mode       — правила кона («transfer» или «podkidnoy»);
          allowed    — перевод разрешён прямо сейчас;
          cards      — карты в руке того же достоинства, что и карты на столе;
          target     — место нового защищающегося (один на один — атакующий);
          targetName — имя адресата перевода;
          reason     — почему перевод недоступен (пусто, если доступен).

        Правила: переводит только защищающийся и только до первого отбоя карты;
        на самом первом ходу партии перевод запрещён; после перевода карт на
        столе не должно стать больше, чем карт в руке нового защищающегося
        (и больше лимита отбоя).
        """

        info: Dict[str, Any] = {
            "mode": self.mode,
            "allowed": False,
            "cards": [],
            "target": None,
            "targetName": "",
            "reason": "",
        }
        if self.mode != "transfer":
            info["reason"] = "Этот кон играется без перевода"
            return info
        if seat != self.defender:
            return info
        hand = list(self.hands[seat]) if 0 <= seat < self.players else []
        ranks = {split_card(str(pair["attack"]))[0] for pair in self.table}
        info["cards"] = [card for card in hand if split_card(card)[0] in ranks]
        if not self.table:
            info["reason"] = "Переводить нечего"
            return info
        if self.turn != seat:
            info["reason"] = "Сейчас не ваш ход"
            return info
        if self.rounds_done == 0:
            # Первый отбой партии: переводить нельзя, только биться или брать.
            info["reason"] = "На первом ходу партии не переводят"
            return info
        if any(pair.get("defend") for pair in self.table):
            info["reason"] = "Перевод возможен только до отбоя"
            return info
        target = self._next_active(self.defender)
        if target is None:
            info["reason"] = "Переводить не на кого"
            return info
        if len(self.table) + 1 > self.BOUT_NEXT:
            info["reason"] = "В отбое уже %d карт — больше не перевести" % len(self.table)
            return info
        if len(self.hands[target]) < len(self.table) + 1:
            info["reason"] = "У %s меньше карт, чем станет на столе" % self.name_of(target)
            return info
        info["target"] = target
        info["targetName"] = self.name_of(target)
        if not info["cards"]:
            info["reason"] = "Нет карты того же достоинства"
            return info
        info["allowed"] = True
        return info

    def _transfer_target(self, seat: int) -> Optional[int]:
        """Кому можно перевести: следующий за защитой активный игрок."""

        info = self._transfer_info(seat)
        return info["target"] if info["allowed"] else None

    def _transferable(self, seat: int) -> Optional[str]:
        target = self._transfer_target(seat)
        if target is None:
            return None
        ranks = {split_card(str(pair["attack"]))[0] for pair in self.table}
        options = [card for card in self.hands[seat] if split_card(card)[0] in ranks]
        return options[0] if options else None

    def _transfer(self, seat: int, card: str) -> None:
        if card not in self.hands[seat]:
            raise GameError("Этой карты нет в руке")
        if self.mode != "transfer":
            raise GameError("Этот кон играется без перевода")
        if seat != self.defender:
            raise GameError("Перевести может только защищающийся")
        info = self._transfer_info(seat)
        if not info["allowed"]:
            raise GameError(str(info["reason"] or "Переводить сейчас нельзя"))
        if card not in info["cards"]:
            raise GameError("Перевод только картой того же достоинства")
        new_defender = int(info["target"])
        old_defender = seat
        self.hands[seat].remove(card)
        self.table.append({"attack": card, "defend": None})
        self.add_log("%s переводит на %s" % (self.name_of(seat), self.name_of(new_defender)))
        # Один на один перевод возвращает атаку прежнему атакующему: он теперь
        # отбивается, а переводивший становится атакующим.
        if new_defender == self.attacker:
            self.attacker = old_defender
        self.defender = new_defender
        self.turn = new_defender
        # Лимит подкидывания дальше считается по руке нового защищающегося.
        self.defender_cards = len(self.hands[new_defender])

    def _draw_order(self) -> List[int]:
        """Порядок добора: атакующий, затем остальные, последним — защищающийся."""

        order: List[int] = []
        cursor = self.attacker
        for _ in range(self.players):
            if cursor != self.defender:
                order.append(cursor)
            cursor = (cursor + 1) % self.players
        if self.defender not in order:
            order.append(self.defender)
        return order

    def _toss_dogony(self) -> None:
        """Боты-атакующие докидывают карты вдогонку перед тем, как защита возьмёт."""

        guard = 0
        while self.table and len(self.table) < self._max_pairs() and guard < self.players * 2:
            guard += 1
            ranks = set(self._table_ranks())
            added = False
            cursor = self.attacker
            for _ in range(self.players):
                if cursor == self.defender or cursor in self.out or not self.is_bot(cursor):
                    cursor = (cursor + 1) % self.players
                    continue
                options = [card for card in self.hands[cursor] if split_card(card)[0] in ranks]
                if options:
                    card = min(options, key=self._card_cost)
                    self.hands[cursor].remove(card)
                    self.table.append({"attack": card, "defend": None})
                    self.add_log(
                        "%s докидывает вдогонку %s" % (self.name_of(cursor), card)
                    )
                    added = True
                    break
                cursor = (cursor + 1) % self.players
            if not added:
                return

    def _finish_round(self, took: bool) -> None:
        if took:
            self._toss_dogony()
        cards: List[str] = []
        for pair in self.table:
            cards.append(str(pair["attack"]))
            if pair.get("defend"):
                cards.append(str(pair["defend"]))
        if took:
            self.hands[self.defender].extend(cards)
            self._sort_hand(self.defender)
            self.add_log("%s забирает %d карт." % (self.name_of(self.defender), len(cards)))
        else:
            self.discard += len(cards)
            self.add_log("%s отбился." % self.name_of(self.defender))
        self.table = []
        self.rounds_done += 1
        if self.rounds_done >= self.MAX_ROUNDS:
            self._finish_by_cards()
            return
        self._draw_to_six(self._draw_order())
        for index in range(self.players):
            if index not in self.out and not self.hands[index]:
                self.out.append(index)
                self.add_log("%s вышел из игры." % self.name_of(index))
        if len(self._active()) <= 1:
            self._finish_game()
            return
        if took:
            nxt = self._next_active(self.defender)
        else:
            nxt = self.defender if self.defender not in self.out else self._next_active(self.defender)
        if nxt is None:
            self._finish_game()
            return
        self._start_round(nxt)

    # ------------------------------------------------------------------ вид
    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        viewer = -1 if seat is None else seat
        hand = list(self.hands[viewer]) if viewer >= 0 else []
        # Правила перевода считает движок: UI только показывает кнопку и причину,
        # поэтому логика не дублируется в JavaScript.
        transfer = self._transfer_info(viewer)
        transfer_cards: List[str] = list(transfer["cards"]) if viewer >= 0 else []
        data = self.base_public(seat)
        data.update(
            {
                "mode": self.mode,
                "trump": self.trump,
                "trumpCard": self.trump_card,
                "deck": len(self.deck),
                "discard": self.discard,
                "table": [
                    {"attack": pair["attack"], "defend": pair.get("defend")} for pair in self.table
                ],
                "hand": hand,
                "counts": [len(item) for item in self.hands],
                "attacker": self.attacker,
                "defender": self.defender,
                "out": list(self.out),
                "maxPairs": self._max_pairs(),
                "canTake": viewer >= 0 and self.turn == viewer and viewer == self.defender,
                "canPass": viewer >= 0
                and self.turn == viewer
                and viewer == self.attacker
                and bool(self.table)
                and not self._undefended(),
                "transferCards": transfer_cards,
                "transfer": transfer,
            }
        )
        return data

    # -------------------------------------------------------------------- бот
    def _card_cost(self, card: str) -> float:
        rank, suit = split_card(card)
        cost = float(self.ranks.index(rank))
        if suit == self.trump:
            cost += 10.0
        if rank == self.trump_card[:-1]:
            cost += 0.5
        return cost

    def _bot_attack(self, seat: int) -> Optional[Dict[str, Any]]:
        hand = self.hands[seat]
        if not hand:
            return None
        level = self.bot_level(seat)
        if not self.table:
            if level == "easy":
                return {"play": self.rng.choice(hand)}
            if level == "hard":
                # Сложный бот бережёт козыри и начинает с младшей некозырной карты.
                plain = [card for card in hand if split_card(card)[1] != self.trump]
                return {"play": min(plain or hand, key=self._card_cost)}
            return {"play": min(hand, key=self._card_cost)}
        if len(self.table) >= self._max_pairs():
            return {"pass": True}
        ranks = set(self._table_ranks())
        options = [card for card in hand if split_card(card)[0] in ranks]
        if not options:
            return {"pass": True}
        if level == "easy":
            return {"play": self.rng.choice(options)}
        if level == "hard":
            defender_cards = len(self.hands[self.defender]) if self.defender is not None else 0
            if defender_cards <= 1:
                # Добиваем защитника старшей картой, чтобы он не отбился.
                return {"play": max(options, key=self._card_cost)}
            plain = [card for card in options if split_card(card)[1] != self.trump]
            if plain:
                return {"play": min(plain, key=self._card_cost)}
        return {"play": min(options, key=self._card_cost)}

    def _bot_defend(self, seat: int) -> Optional[Dict[str, Any]]:
        undefended = self._undefended()
        if not undefended:
            return None
        level = self.bot_level(seat)
        hand = self.hands[seat]
        pair = self.table[undefended[0]]
        attack = str(pair["attack"])
        if self.mode == "transfer" and not any(item.get("defend") for item in self.table):
            transfer = self._transferable(seat)
            if transfer is not None and (level != "easy" or self.rng.random() < 0.5):
                new_defender = self._next_active(self.defender)
                if new_defender is not None and len(self.hands[new_defender]) > 0:
                    return {"play": transfer, "transfer": True}
        beating = [card for card in hand if self._beats(attack, card, self.trump)]
        if not beating:
            return {"take": True}
        if level == "easy":
            if self.rng.random() < 0.25:
                return {"take": True}
            return {"play": self.rng.choice(beating)}
        best = min(beating, key=self._card_cost)
        if level == "hard":
            trump_used = split_card(best)[1] == self.trump and split_card(attack)[1] != self.trump
            if trump_used and not self.deck:
                # Без колоды козырь дорог: при большой руке иногда лучше взять.
                if len(hand) >= 4 and self.rng.random() < 0.35:
                    return {"take": True}
            if len(hand) <= 2 and self.rng.random() < 0.5:
                return {"play": max(beating, key=self._card_cost)}
            return {"play": best}
        tried_trump = split_card(best)[1] == self.trump and split_card(attack)[1] != self.trump
        if tried_trump and not self.deck and len(hand) <= 2:
            return {"take": True}
        return {"play": best}

    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if self.finished or self.turn != seat:
            return None
        if seat == self.attacker:
            return self._bot_attack(seat)
        if seat == self.defender:
            return self._bot_defend(seat)
        return None


CVET_ORDER = {value: index for index, value in enumerate(CVET_VALUES)}


class Cvetosbros(BaseGame):
    """Цветосброс: 108 карт, 2–8 игроков, «+2», «+4», заворот, пропуск и крик «Последняя!»."""

    game_id = "cvetosbros"
    title = "Цветосброс"
    min_players = 2
    max_players = 8

    def start(self) -> None:
        deck: List[Dict[str, Any]] = []
        for color in CVET_COLORS:
            deck.append({"color": color, "value": "0"})
            for value in CVET_VALUES[1:]:
                deck.append({"color": color, "value": value})
                deck.append({"color": color, "value": value})
        for value in ("wild", "wild4"):
            for _ in range(4):
                deck.append({"color": "W", "value": value})
        self.rng.shuffle(deck)
        self.hands: List[List[Dict[str, Any]]] = [[] for _ in range(self.players)]
        for _ in range(7):
            for seat in range(self.players):
                if deck:
                    self.hands[seat].append(deck.pop())
        first = 0
        while first < len(deck) and deck[first]["color"] == "W":
            first += 1
        if first >= len(deck):
            first = 0
        top = deck.pop(first)
        deck.append(top)
        self.draw_pile = deck
        self.discard = [top]
        self.current = top["color"] if top["color"] != "W" else self.rng.choice(CVET_COLORS)
        self.direction = 1
        self.drew: Optional[int] = None
        self.drawn_card: Optional[int] = None
        self.shout_ready: set = set()
        self.shout_pending: Optional[int] = None
        self.turn = 0
        next_id = 0
        for hand in self.hands:
            for card in hand:
                card["id"] = next_id
                next_id += 1
        for card in self.draw_pile:
            card["id"] = next_id
            next_id += 1
        self.add_log("Верхняя карта %s, цвет %s." % (self._label(top), self._color_name(self.current)))

    # ------------------------------------------------------------- служебное
    @staticmethod
    def _color_name(color: str) -> str:
        return {"R": "красный", "G": "зелёный", "B": "синий", "Y": "жёлтый"}.get(color, "любой")

    @staticmethod
    def _label(card: Dict[str, Any]) -> str:
        names = {
            "skip": "пропуск",
            "rev": "заворот",
            "+2": "+2",
            "wild": "заказ цвета",
            "wild4": "+4",
        }
        return "%s (%s)" % (names.get(card["value"], card["value"]), card["color"])

    def _next(self, seat: int, step: int = 1) -> int:
        return (seat + self.direction * step) % self.players

    def _top(self) -> Dict[str, Any]:
        return self.discard[-1]

    def _reshuffle(self) -> None:
        if len(self.discard) <= 1:
            return
        top = self.discard[-1]
        rest = self.discard[:-1]
        self.rng.shuffle(rest)
        self.draw_pile.extend(rest)
        self.discard = [top]

    def _draw(self, seat: int, count: int) -> List[Dict[str, Any]]:
        drawn: List[Dict[str, Any]] = []
        for _ in range(count):
            if not self.draw_pile:
                self._reshuffle()
            if not self.draw_pile:
                break
            card = self.draw_pile.pop()
            self.hands[seat].append(card)
            drawn.append(card)
        return drawn

    def _has_color(self, seat: int, color: str) -> bool:
        return any(card["color"] == color for card in self.hands[seat])

    def _playable(self, card: Dict[str, Any]) -> bool:
        if card["color"] == "W":
            return True
        if card["color"] == self.current:
            return True
        return str(card["value"]) == str(self._top()["value"])

    def _any_playable(self) -> bool:
        return any(
            self._playable(card) for hand in self.hands for card in hand
        )

    def _apply_shout_penalty(self, actor: int) -> None:
        pending = self.shout_pending
        if pending is None or pending == actor:
            return
        self._draw(pending, 2)
        self.shout_ready.discard(pending)
        self.add_log(
            "%s забыл крикнуть «Последняя!» и берёт две карты." % self.name_of(pending)
        )
        self.shout_pending = None

    def _hand_index(self, seat: int, value: Any) -> int:
        try:
            target = int(value)
        except (TypeError, ValueError):
            raise GameError("Некорректная карта")
        for index, card in enumerate(self.hands[seat]):
            if int(card.get("id", -1)) == target:
                return index
        raise GameError("Этой карты нет в руке")

    def _best_color(self, seat: int) -> str:
        counts = {color: 0 for color in CVET_COLORS}
        for card in self.hands[seat]:
            if card.get("color") in counts:
                counts[str(card["color"])] += 1
        best = max(CVET_COLORS, key=lambda color: counts[color])
        if counts[best] == 0:
            return str(self.rng.choice(CVET_COLORS))
        return best

    def _play_card(self, seat: int, index: int, color: str = "") -> Dict[str, Any]:
        card = self.hands[seat].pop(index)
        chosen = ""
        if card["color"] == "W":
            candidate = str(color or "").upper()
            chosen = candidate if candidate in CVET_COLORS else self._best_color(seat)
            self.current = chosen
        else:
            self.current = str(card["color"])
        self.discard.append(card)
        self.add_log(
            "%s играет %s%s"
            % (
                self.name_of(seat),
                self._label(card),
                " — цвет %s" % self._color_name(chosen) if chosen else "",
            )
        )
        step = 1
        if card["value"] == "rev":
            self.direction *= -1
            if self.players == 2:
                step = 2
        elif card["value"] == "skip":
            victim = self._next(seat)
            self.add_log("%s пропускает ход." % self.name_of(victim))
            step = 2
        elif card["value"] in ("+2", "wild4"):
            victim = self._next(seat)
            count = 2 if card["value"] == "+2" else 4
            self._draw(victim, count)
            self.add_log(
                "%s берёт %d карт и пропускает ход." % (self.name_of(victim), count)
            )
            step = 2
        self.drew = None
        self.drawn_card = None
        if not self.hands[seat]:
            self.shout_ready.discard(seat)
            self.shout_pending = None
            self.finish(seat, "%s избавился от карт — победа!" % self.name_of(seat))
            return card
        if len(self.hands[seat]) == 1:
            if self.is_bot(seat):
                self.shout_ready.add(seat)
                self.add_log("%s кричит «Последняя!»" % self.name_of(seat))
            else:
                self.shout_pending = seat
                self.add_log(
                    "%s остался с одной картой — скорее кричите «Последняя!»."
                    % self.name_of(seat)
                )
        else:
            self.shout_ready.discard(seat)
        self.turn = self._next(seat, step)
        return card

    # ------------------------------------------------------------------ ходы
    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if self.finished:
            raise GameError("Игра завершена")
        if action.get("shout") and "card" not in action:
            if len(self.hands[seat]) > 1:
                raise GameError("«Последняя!» кричат только с одной картой на руках")
            self.shout_ready.add(seat)
            if self.shout_pending == seat:
                self.shout_pending = None
            self.add_log("%s кричит «Последняя!»" % self.name_of(seat))
            return
        self._need_turn(seat, self.turn, "Сейчас ходит другой игрок")
        self._apply_shout_penalty(seat)
        if self.finished:
            return
        if action.get("pass"):
            if self.drew != seat:
                raise GameError("Пропустить ход можно только после добора карты")
            self.drew = None
            self.drawn_card = None
            self.turn = self._next(seat)
            self.add_log("%s пропускает ход." % self.name_of(seat))
            return
        if action.get("draw"):
            if self.drew == seat:
                raise GameError("Вы уже добрали карту — сыграйте её или пропустите ход")
            drawn = self._draw(seat, 1)
            if not drawn:
                if not self._any_playable():
                    self.finish(None, "Играть нечем — ничья.")
                    return
                self.add_log("Колода пуста — %s пропускает ход." % self.name_of(seat))
                self.turn = self._next(seat)
                return
            card = drawn[0]
            self.add_log("%s берёт карту из колоды." % self.name_of(seat))
            self.shout_ready.discard(seat)
            if self._playable(card):
                self.drew = seat
                self.drawn_card = int(card["id"])
            else:
                self.turn = self._next(seat)
            return
        if "card" not in action:
            raise GameError("Неизвестное действие")
        index = self._hand_index(seat, action.get("card"))
        card = self.hands[seat][index]
        if self.drew == seat and int(card["id"]) != int(self.drawn_card or -2):
            raise GameError("После добора можно сыграть только взятую карту")
        if not self._playable(card):
            raise GameError("Эту карту нельзя положить на верхнюю")
        self._play_card(seat, index, str(action.get("color") or ""))
        if action.get("shout") and not self.finished and len(self.hands[seat]) <= 1:
            self.shout_ready.add(seat)
            self.shout_pending = None
            self.add_log("%s кричит «Последняя!»" % self.name_of(seat))

    # ------------------------------------------------------------------ вид
    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        viewer = -1 if seat is None else int(seat)
        hand = [dict(card) for card in self.hands[viewer]] if viewer >= 0 else []
        playable: List[int] = []
        if viewer >= 0 and not self.finished and self.turn == viewer:
            playable = [int(card["id"]) for card in hand if self._playable(card)]
        top = self._top()
        data = self.base_public(seat)
        data.update(
            {
                "top": {"color": top["color"], "value": top["value"]},
                "current": self.current,
                "direction": self.direction,
                "deck": len(self.draw_pile),
                "discardCount": len(self.discard),
                "hand": hand,
                "counts": [len(item) for item in self.hands],
                "playable": playable,
                "drew": self.drew,
                "drawnCard": self.drawn_card,
                "canDraw": viewer >= 0
                and not self.finished
                and self.turn == viewer
                and self.drew != viewer,
                "canPass": viewer >= 0 and not self.finished and self.drew == viewer,
                "canShout": viewer >= 0
                and len(self.hands[viewer]) == 1
                and viewer not in self.shout_ready,
                "shoutPending": self.shout_pending,
                "shoutReady": sorted(self.shout_ready),
            }
        )
        return data

    # -------------------------------------------------------------------- бот
    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if self.finished:
            return None
        hand = self.hands[seat]
        level = self.bot_level(seat)
        if len(hand) == 1 and seat not in self.shout_ready:
            # Лёгкий бот иногда забывает крикнуть «Последняя!».
            if level == "easy" and self.rng.random() < 0.4:
                pass
            else:
                return {"shout": True}
        if self.turn != seat:
            return None
        if self.drew == seat:
            card = None
            for item in hand:
                if int(item["id"]) == int(self.drawn_card or -1):
                    card = item
                    break
            if card is not None:
                return {"card": int(card["id"]), "color": self._best_color(seat)}
            return {"pass": True}
        options = [card for card in hand if self._playable(card)]
        if not options:
            return {"draw": True}
        if level == "easy":
            card = self.rng.choice(options)
            color = str(self.rng.choice(CVET_COLORS)) if card["color"] == "W" else self._best_color(seat)
            return {"card": int(card["id"]), "color": color}

        def cost(card: Dict[str, Any]) -> float:
            value = str(card["value"])
            try:
                rank = float(CVET_VALUES.index(value))
            except ValueError:
                rank = 20.0
            weight = rank
            if card["color"] == "W":
                weight += 40.0
            elif card["color"] != self.current:
                weight += 20.0
            if value in ("+2", "wild4", "skip", "rev"):
                weight -= 6.0
            return weight

        if level == "hard":
            step = self.direction if self.players > 2 else 1
            rival = (seat + step) % self.players
            pressure = len(self.hands[rival]) <= 2

            def hard_cost(card: Dict[str, Any]) -> float:
                value = str(card["value"])
                weight = cost(card)
                if pressure and value in ("+2", "wild4"):
                    weight -= 45.0
                elif pressure and value in ("skip", "rev"):
                    weight -= 22.0
                if value == "wild4" and not pressure:
                    weight += 18.0
                if value == "skip" and self.players == 2:
                    weight -= 4.0
                return weight

            card = min(options, key=hard_cost)
            return {"card": int(card["id"]), "color": self._best_color(seat)}
        card = min(options, key=cost)
        return {"card": int(card["id"]), "color": self._best_color(seat)}


SUIT_TITLES = {"S": "пики", "H": "черви", "D": "бубны", "C": "трефы"}


class Kozel(BaseGame):
    """Народный «Козёл»: 54 карты, джокеры, сменный козырь и «глазки» до 12.

    Партия — конечный автомат:

    * ``attack`` — ход атакующего: он выкладывает 1..N карт одного номинала;
    * ``defend`` — ход защитника: покрыть все карты, перевести ход или взять;
    * ``round_end`` — подсчёт очков раунда и начисление штрафов;
    * ``match_end`` — кто-то набрал 12 штрафных баллов и «остался козлом».

    После каждого круга (розыгрыша стола) игроки по очереди добирают до шести
    карт, начиная с ходившего, поэтому отдельной фазы добора наружу нет.
    """

    game_id = "kozel"
    title = "Козёл"
    min_players = 2
    max_players = 4
    TARGET_SCORE = KOZEL_TARGET
    HAND_LIMIT = KOZEL_HAND_LIMIT
    ROUND_POINTS = KOZEL_TOTAL_POINTS
    JOKER_TRUMP = dict(KOZEL_JOKER_TRUMP)
    DEFAULT_JOKER_TRUMP = KOZEL_DEFAULT_JOKER_TRUMP
    PHASES = ("attack", "defend", "round_end", "match_end")

    # ---------------------------------------------------------------- партия
    def start(self) -> None:
        try:
            target = int(self.options.get("target") or self.TARGET_SCORE)
        except (TypeError, ValueError):
            target = self.TARGET_SCORE
        self.target = max(2, min(30, target))
        mode = str(self.options.get("jokerTrump") or self.DEFAULT_JOKER_TRUMP).strip().lower()
        self.joker_trump = mode if mode in self.JOKER_TRUMP else self.DEFAULT_JOKER_TRUMP
        self.eyes = [0] * self.players
        self.stake = 1
        self.dealer = self.rng.randrange(self.players)
        self.round_number = 0
        self.history: List[Dict[str, Any]] = []
        self.trump_changed = False
        self.last_trump_change = ""
        self.phase = "attack"
        self._start_round()

    def _start_round(self) -> None:
        """Новая раздача: по шесть карт всем и открытый козырь в середине."""

        self.round_number += 1
        deck = kozel_deck()
        self.rng.shuffle(deck)
        self.hands = [[] for _ in range(self.players)]
        for _ in range(self.HAND_LIMIT):
            for seat in range(self.players):
                if deck:
                    self.hands[seat].append(deck.pop())
        self.deck = deck
        self.piles = [[] for _ in range(self.players)]
        self.round_points = [0] * self.players
        self.attack: List[Dict[str, Any]] = []
        self.defense: List[Dict[str, Any]] = []
        self.trump = ""
        self.trump_card = ""
        self.trump_pos = -1
        self._open_trump_card()
        for seat in range(self.players):
            self._sort_hand(seat)
        self.phase = "attack"
        self.trick_number = 1
        self.attacker = self._first_attacker()
        self.defender = self._defender_for(self.attacker) if self.attacker is not None else None
        if self.attacker is None or self.defender is None:
            self._finish_round()
            return
        self.turn = self.attacker
        self.add_log(
            "Раунд %d: по %d карт, козырь %s%s."
            % (
                self.round_number,
                self.HAND_LIMIT,
                kozel_trump_title(self.trump),
                (" — открыта %s" % self.trump_card) if self.trump_card else "",
            )
        )

    def _first_attacker(self) -> Optional[int]:
        for step in range(1, self.players + 1):
            seat = self._next_seat(self.dealer, step)
            if self.hands[seat]:
                return seat
        return None

    # --------------------------------------------------------------- козырь
    def _open_trump_card(self) -> str:
        """Кладёт открытую карту в середину колоды и объявляет козырь."""

        limit = len(self.deck)
        while self.deck and limit > 0:
            limit -= 1
            card = str(self.deck.pop(0)).upper()
            if kozel_is_joker(card) and self.joker_trump == "next" and self.deck:
                # Джокер уходит в низ колоды, козырь назначит следующая карта.
                self.deck.append(card)
                continue
            self.trump_pos = len(self.deck) // 2
            self.deck.insert(self.trump_pos, card)
            self.trump_card = card
            self.trump = kozel_card_color(card) if kozel_is_joker(card) else kozel_suit(card)
            return card
        self.trump_card = ""
        self.trump_pos = -1
        return ""

    def _draw_card(self) -> str:
        """Верхняя карта колоды; уход открытой карты меняет козырь."""

        if not self.deck:
            return ""
        card = str(self.deck.pop(0)).upper()
        if self.trump_card and self.trump_pos <= 0:
            self.trump_card = ""
            self.trump_pos = -1
            if not self.trump_changed:
                self._switch_trump()
        elif self.trump_pos > 0:
            self.trump_pos -= 1
        return card

    def _switch_trump(self) -> None:
        """Открытая карта ушла в руку — открываем новую: один раз за партию."""

        self.trump_changed = True
        fresh = self._open_trump_card()
        self.last_trump_change = self.trump
        if fresh:
            self.add_log(
                "Открытая карта ушла в руку — новый козырь: %s (%s)."
                % (kozel_trump_title(self.trump), fresh)
            )
        else:
            self.add_log("Открытая карта ушла в руку, но колода пуста — козырь прежний.")

    def _draw_until(self, start: int) -> None:
        """Добор до шести карт по очереди, начиная с ходившего."""

        if not self.deck:
            return
        for seat in self._seats_from(start):
            while len(self.hands[seat]) < self.HAND_LIMIT and self.deck:
                card = self._draw_card()
                if not card:
                    break
                self.hands[seat].append(card)
        for seat in range(self.players):
            self._sort_hand(seat)

    # ------------------------------------------------------------ служебное
    def _next_seat(self, seat: int, step: int = 1) -> int:
        return (int(seat) + int(step)) % self.players

    def _seats_from(self, start: int) -> List[int]:
        return [self._next_seat(start, step) for step in range(self.players)]

    def _sort_key(self, card: str) -> Tuple[int, int]:
        joker = 1 if kozel_is_joker(card) else 0
        trump = 1 if kozel_is_trump(card, self.trump) else 0
        return (joker * 2 + trump, kozel_weight(card))

    def _sort_hand(self, seat: int) -> None:
        self.hands[seat].sort(key=self._sort_key, reverse=True)

    def _defender_for(self, seat: int) -> Optional[int]:
        """Следующий по часовой стрелке игрок, у которого есть карты."""

        for step in range(1, self.players):
            candidate = self._next_seat(seat, step)
            if self.hands[candidate]:
                return candidate
        return None

    def _free_targets(self) -> List[str]:
        covered = {str(item.get("target") or "") for item in self.defense}
        return [str(item["card"]) for item in self.attack if str(item["card"]) not in covered]

    def _covers(self, seat: int) -> Dict[str, List[str]]:
        """Какие карты руки и какие атакующие карты они могут побить."""

        free = self._free_targets()
        result: Dict[str, List[str]] = {}
        for card in self.hands[seat]:
            hits = [target for target in free if kozel_beats(card, target, self.trump)]
            if hits:
                result[card] = hits
        return result

    def _transfer_cards(self, seat: int) -> List[str]:
        """Карты, которыми можно перевести ход на следующего игрока."""

        if self.defense or not self.attack:
            return []
        target = self._defender_for(seat)
        if target is None or target == self.attacker:
            return []
        if len(self.hands[target]) < len(self.attack) + 1:
            return []
        lead = kozel_rank(self.attack[0]["card"])
        return [
            card
            for card in self.hands[seat]
            if not kozel_is_joker(card) and kozel_rank(card) == lead
        ]

    def _attack_points(self) -> int:
        return sum(kozel_points(str(item["card"])) for item in self.attack)

    def _recount_points(self) -> None:
        self.round_points = [
            sum(kozel_points(str(card)) for card in pile) for pile in self.piles
        ]

    @staticmethod
    def _penalty_for(points: int) -> int:
        """Штраф за раунд: 31+ — 2 «глазка», 1–30 — 4, сухой — 6."""

        if points >= 31:
            return 2
        if points >= 1:
            return 4
        return 6

    @staticmethod
    def _card_list(value: Any) -> List[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            raise GameError("Некорректный список карт")
        result: List[str] = []
        for item in value:
            text = str(item or "").strip().upper()
            if text and text not in result:
                result.append(text)
        return result


    # ---------------------------------------------------------- исход хода
    def _collect_table(self, taker: int) -> int:
        """Все карты стола уходят в личную стопку взяток игрока."""

        cards = [str(item["card"]) for item in self.attack]
        cards.extend(str(item["card"]) for item in self.defense)
        self.piles[taker].extend(cards)
        self.attack = []
        self.defense = []
        self._recount_points()
        return len(cards)

    def _after_trick(self, draw_from: int, next_attacker: Optional[int]) -> None:
        """Добор после круга и назначение нового захода."""

        self.trick_number += 1
        self._draw_until(draw_from)
        if not self.deck and all(not hand for hand in self.hands):
            self._finish_round()
            return
        start = draw_from if next_attacker is None else next_attacker
        candidate: Optional[int] = None
        for seat in self._seats_from(start):
            if self.hands[seat]:
                candidate = seat
                break
        defender = self._defender_for(candidate) if candidate is not None else None
        if candidate is None or defender is None:
            self._finish_round()
            return
        self.attacker = candidate
        self.defender = defender
        self.phase = "attack"
        self.turn = candidate

    # ------------------------------------------------------------- подсчёт
    def _finish_round(self) -> None:
        self._recount_points()
        points = list(self.round_points)
        top = max(points) if points else 0
        leaders = [seat for seat, value in enumerate(points) if value == top]
        tie = len(leaders) > 1
        stake = self.stake
        penalties = [0] * self.players
        if tie:
            self.stake = min(8, self.stake * 2)
            self.add_log(
                "Раунд %d: ничья лидеров (%d очк.) — штрафов нет, ставка следующего раунда ×%d."
                % (self.round_number, top, self.stake)
            )
        else:
            winner = leaders[0]
            for seat in range(self.players):
                if seat == winner:
                    continue
                penalties[seat] = self._penalty_for(points[seat]) * stake
                self.eyes[seat] += penalties[seat]
            self.stake = 1
            self.add_log(
                "Раунд %d: %s."
                % (
                    self.round_number,
                    ", ".join(
                        "%s — %d очк.%s"
                        % (
                            self.name_of(seat),
                            points[seat],
                            (" (+%d глаз.)" % penalties[seat]) if penalties[seat] else " (лидер)",
                        )
                        for seat in range(self.players)
                    ),
                )
            )
        self.history.append(
            {
                "round": self.round_number,
                "points": points,
                "penalties": penalties,
                "eyes": list(self.eyes),
                "tie": tie,
                "stake": stake,
            }
        )
        self.phase = "round_end"
        losers = [seat for seat in range(self.players) if self.eyes[seat] >= self.target]
        if losers:
            loser = max(losers, key=lambda seat: (self.eyes[seat], -seat))
            self._finish_match(loser)
            return
        self.dealer = self._next_seat(self.dealer)
        self._start_round()

    def _finish_match(self, loser: int) -> None:
        rivals = [seat for seat in range(self.players) if seat != loser]
        winner = min(rivals, key=lambda seat: (self.eyes[seat], seat)) if rivals else loser
        self.phase = "match_end"
        text = "%s набрал %d штрафных — он остаётся козлом. Победил %s." % (
            self.name_of(loser),
            self.eyes[loser],
            self.name_of(winner),
        )
        self.add_log(text)
        self.finish(winner, text)


    # ------------------------------------------------------------ ходы игры
    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if self.finished:
            raise GameError("Партия завершена")
        if not isinstance(action, dict) or not action:
            raise GameError("Пустое действие")
        kind = str(action.get("action") or action.get("type") or "").strip().lower()
        card = str(action.get("card") or "").strip().upper()
        target = str(action.get("target") or "").strip().upper()
        cards = self._card_list(action.get("cards"))
        if card and card not in cards:
            cards.append(card)
        if self.phase == "attack":
            self._need_turn(seat, self.attacker, "Сейчас заходит другой игрок")
            if not cards:
                raise GameError("Выберите карту для захода")
            self._attack_play(seat, cards)
            return
        if self.phase == "defend":
            self._need_turn(seat, self.defender, "Сейчас защищается другой игрок")
            if kind in ("take", "pass", "vzyat"):
                self._defend_take(seat, cards)
                return
            if kind in ("defend", "cover-many", "plan"):
                plan = action.get("plan")
                if not isinstance(plan, dict) or not plan:
                    raise GameError("Нет плана защиты")
                self._defend_cover(seat, plan)
                return
            if not card:
                raise GameError("Выберите карту")
            if kind in ("transfer", "translate"):
                self._defend_transfer(seat, card)
                return
            hits = self._covers(seat).get(card) or []
            if hits and (not target or target in hits):
                self._defend_cover(seat, {target or hits[0]: card})
                return
            if card in self._transfer_cards(seat):
                self._defend_transfer(seat, card)
                return
            raise GameError("Этой картой нельзя защититься")
        raise GameError("Сейчас ход невозможен")

    def _attack_play(self, seat: int, cards: List[str]) -> None:
        """Заход: одна или несколько карт одного номинала."""

        if self.attack:
            raise GameError("Заход уже сделан")
        hand = self.hands[seat]
        for card in cards:
            if card not in hand:
                raise GameError("Этой карты нет в руке: %s" % card)
        ranks = {kozel_rank(card) for card in cards}
        if len(ranks) > 1:
            raise GameError("Заходить можно только картами одного номинала")
        for card in cards:
            hand.remove(card)
            self.attack.append({"card": card, "seat": seat})
        self.add_log("%s заходит: %s." % (self.name_of(seat), ", ".join(cards)))
        if self.defender is None or not self.hands[self.defender]:
            # Защищаться некому — карты уходят в его стопку без доклада.
            taker = self.defender if self.defender is not None else seat
            self._collect_table(taker)
            self.add_log("%s остался без карт — забирает взятку." % self.name_of(taker))
            self._after_trick(seat, self._next_seat(taker))
            return
        self.phase = "defend"
        self.turn = self.defender


    def _defend_cover(self, seat: int, plan: Dict[str, Any]) -> None:
        """Покрытие атакующих карт: план «атакующая карта → карта защиты»."""

        pairs: List[Tuple[str, str]] = []
        for raw_target, raw_card in plan.items():
            pairs.append(
                (str(raw_target or "").strip().upper(), str(raw_card or "").strip().upper())
            )
        free = self._free_targets()
        hand = list(self.hands[seat])
        used: List[str] = []
        for target, card in pairs:
            if target not in free:
                raise GameError("Эта атакующая карта уже побита: %s" % target)
            if card in used:
                raise GameError("Одной картой нельзя бить дважды")
            if card not in hand:
                raise GameError("Этой карты нет в руке: %s" % card)
            if not kozel_beats(card, target, self.trump):
                raise GameError("%s не бьёт %s" % (card, target))
            used.append(card)
            free.remove(target)
        for target, card in pairs:
            self.hands[seat].remove(card)
            self.defense.append({"card": card, "seat": seat, "target": target})
        self.add_log(
            "%s бьёт: %s." % (self.name_of(seat), ", ".join(card for _, card in pairs))
        )
        if free:
            self.phase = "defend"
            self.turn = seat
            return
        taken = len(self.attack)
        self._collect_table(seat)
        self.add_log(
            "%s отбился и забирает %d карт(ы) в стопку взяток." % (self.name_of(seat), taken)
        )
        self._after_trick(self.attacker if self.attacker is not None else seat, seat)

    def _defend_take(self, seat: int, cards: List[str]) -> None:
        """Взятие без боя: карты стола и столько же своих карт в закрытую."""

        if not self.attack:
            raise GameError("Брать нечего")
        hand = self.hands[seat]
        need = min(len(self.attack), len(hand))
        report: List[str] = []
        if cards:
            report = list(cards)
            if len(set(report)) != len(report):
                raise GameError("Карты в докладе повторяются")
            for card in report:
                if card not in hand:
                    raise GameError("Этой карты нет в руке: %s" % card)
            if len(report) != need:
                raise GameError("Нужно доложить ровно %d карт" % need)
        else:
            report = sorted(hand, key=self._sort_key)[:need]
        table = self._collect_table(seat)
        for card in report:
            hand.remove(card)
            self.piles[seat].append(card)
        self._recount_points()
        self.add_log(
            "%s берёт %d карт со стола и докладывает %d в закрытую."
            % (self.name_of(seat), table, len(report))
        )
        self._after_trick(
            self.attacker if self.attacker is not None else seat, self._next_seat(seat)
        )

    def _defend_transfer(self, seat: int, card: str) -> None:
        """Перевод: карта того же номинала переводит ход на следующего игрока."""

        if self.defense:
            raise GameError("Переводить можно только до отбоя")
        if kozel_is_joker(card):
            raise GameError("Джокером переводить нельзя")
        if card not in self.hands[seat]:
            raise GameError("Этой карты нет в руке: %s" % card)
        if not self.attack:
            raise GameError("Переводить нечего")
        lead = kozel_rank(self.attack[0]["card"])
        if kozel_rank(card) != lead:
            raise GameError("Перевод возможен только картой того же номинала")
        target = self._defender_for(seat)
        if target is None or target == self.attacker:
            raise GameError("Переводить некуда: за столом всего двое")
        if len(self.hands[target]) < len(self.attack) + 1:
            raise GameError("У следующего игрока не хватает карт для защиты")
        self.hands[seat].remove(card)
        self.attack.append({"card": card, "seat": seat, "transfer": True})
        self.add_log(
            "%s переводит ход на %s: %s." % (self.name_of(seat), self.name_of(target), card)
        )
        self.defender = target
        if not self.hands[target]:
            self._defend_take(target, [])
            return
        self.phase = "defend"
        self.turn = target


    # ---------------------------------------------------------------- обзор
    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        data = self.base_public(seat)
        viewer = -1 if seat is None else int(seat)
        hand = list(self.hands[viewer]) if 0 <= viewer < self.players else []
        my_turn = 0 <= viewer < self.players and not self.finished and self.turn == viewer
        playable: List[str] = []
        covers: Dict[str, List[str]] = {}
        transfer: List[str] = []
        if my_turn and self.phase == "attack":
            playable = list(hand)
        elif my_turn and self.phase == "defend":
            covers = self._covers(viewer)
            transfer = self._transfer_cards(viewer)
            playable = [card for card in hand if card in covers or card in transfer]
        data.update(
            {
                "phase": self.phase,
                "styleTitle": "Народный",
                "styleSub": "54 карты · джокеры · сменный козырь",
                "round": self.round_number,
                "trickNumber": self.trick_number,
                "trump": self.trump,
                "trumpTitle": kozel_trump_title(self.trump),
                "trumpColor": kozel_trump_color(self.trump),
                "trumpSuits": list(kozel_trump_suits(self.trump)),
                "trumpCard": self.trump_card,
                "trumpChanged": self.trump_changed,
                "lastTrumpChange": self.last_trump_change,
                "jokerTrump": self.joker_trump,
                "jokerTrumpTitle": self.JOKER_TRUMP.get(self.joker_trump, ""),
                "deckLeft": len(self.deck),
                "handLimit": self.HAND_LIMIT,
                "hand": hand,
                "counts": [len(item) for item in self.hands],
                "playable": playable,
                "covers": covers,
                "transferCards": transfer,
                "canTake": bool(my_turn and self.phase == "defend"),
                "attack": [dict(item) for item in self.attack],
                "defense": [dict(item) for item in self.defense],
                "attacker": self.attacker,
                "defender": self.defender,
                "freeTargets": self._free_targets(),
                "points": list(self.round_points),
                "piles": [len(pile) for pile in self.piles],
                "eyes": list(self.eyes),
                "target": self.target,
                "stake": self.stake,
                "limit": self.ROUND_POINTS,
                "dealer": self.dealer,
                "order": self._seats_from(self.dealer),
                "history": [dict(item) for item in self.history[-6:]],
                "restriction": self._restriction(viewer, my_turn, covers, transfer),
            }
        )
        return data

    def _restriction(
        self,
        viewer: int,
        my_turn: bool,
        covers: Dict[str, List[str]],
        transfer: List[str],
    ) -> Dict[str, str]:
        if self.finished:
            return {"kind": "done", "suit": "", "text": "Партия завершена"}
        if not my_turn:
            if self.phase == "defend" and self.defender is not None:
                return {
                    "kind": "wait",
                    "suit": "",
                    "text": "Отбивается %s" % self.name_of(self.defender),
                }
            if self.attacker is not None:
                return {
                    "kind": "wait",
                    "suit": "",
                    "text": "Заходит %s" % self.name_of(self.attacker),
                }
            return {"kind": "wait", "suit": "", "text": "Ожидание хода"}
        if self.phase == "attack":
            return {
                "kind": "lead",
                "suit": "",
                "text": "Ваш заход: выложите карту (можно несколько одного номинала)",
            }
        if covers:
            text = "Побейте карты на столе"
            if transfer:
                text += " или переведите ход картой того же номинала"
            return {"kind": "defend", "suit": "", "text": text}
        if transfer:
            return {
                "kind": "transfer",
                "suit": "",
                "text": "Бить нечем — переведите ход или заберите взятку",
            }
        return {
            "kind": "take",
            "suit": "",
            "text": "Бить нечем — заберите карты взятки",
        }


    # ------------------------------------------------------------------ бот
    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if self.finished or self.turn != seat or not 0 <= seat < self.players:
            return None
        if self.phase == "attack" and self.attacker == seat:
            return self._bot_attack(seat)
        if self.phase == "defend" and self.defender == seat:
            return self._bot_defend(seat)
        return None

    def _bot_attack(self, seat: int) -> Optional[Dict[str, Any]]:
        hand = list(self.hands[seat])
        if not hand:
            return None
        level = self.bot_level(seat)
        if level == "easy":
            return {"action": "play", "cards": [str(self.rng.choice(hand))]}
        groups: Dict[str, List[str]] = {}
        for card in hand:
            groups.setdefault(kozel_rank(card), []).append(card)
        ranked = sorted(
            groups.items(),
            key=lambda item: (
                sum(kozel_points(card) for card in item[1]),
                1 if all(kozel_is_trump(card, self.trump) for card in item[1]) else 0,
                min(kozel_weight(card) for card in item[1]),
            ),
        )
        rank, cards = ranked[0]
        defender_hand = len(self.hands[self.defender]) if self.defender is not None else 0
        limit = 3 if level == "hard" else 2
        count = max(1, min(len(cards), max(1, defender_hand), limit))
        return {"action": "play", "cards": list(cards[:count])}

    def _bot_defend(self, seat: int) -> Optional[Dict[str, Any]]:
        level = self.bot_level(seat)
        free = self._free_targets()
        if not free:
            return None
        if level == "easy":
            pairs = [
                (target, card)
                for target in free
                for card in self.hands[seat]
                if kozel_beats(card, target, self.trump)
            ]
            if pairs:
                target, card = self.rng.choice(pairs)
                return {"action": "defend", "plan": {target: card}}
            return {"action": "take"}
        plan = self._bot_plan(seat)
        transfers = self._transfer_cards(seat)
        if transfers and (
            plan is None or (level == "hard" and self._attack_points() >= 10)
        ):
            card = min(transfers, key=self._sort_key)
            return {"action": "transfer", "card": card}
        if plan:
            return {"action": "defend", "plan": plan}
        return {"action": "take"}

    def _bot_plan(self, seat: int) -> Optional[Dict[str, str]]:
        """Жадное покрытие: на каждую атакующую карту — самая дешёвая защита."""

        hand = list(self.hands[seat])
        free = self._free_targets()
        plan: Dict[str, str] = {}
        used: List[str] = []
        for target in sorted(free, key=lambda card: -kozel_weight(card)):
            options = [
                card for card in hand if card not in used and kozel_beats(card, target, self.trump)
            ]
            if not options:
                return None
            card = min(options, key=self._sort_key)
            plan[target] = card
            used.append(card)
        return plan or None



class Poker(BaseGame):
    """Кэш-игра на троих режимах: холдем, омаха и 5-card draw.

    За столом до восьми мест (2–8). Блайнды фиксированные (10/20), стек каждого
    места — 1000 фишек; после раздачи банк делится по сайд-потам. Докупки нет:
    место с нулевым стеком выбывает (defeat), партия идёт дальше, пока за
    столом не останется один игрок.
    """

    game_id = "poker"
    title = "Покер"
    min_players = 2
    max_players = 8
    START_STACK = 1000
    SMALL_BLIND = 10
    BIG_BLIND = 20
    ANTE = 10
    MAX_DISCARD = 5
    # Причина выбывания: попадает в журнал стола и на экран результатов.
    BUST_REASON = "закончились фишки"
    STREET_LABELS: Dict[str, str] = {
        "idle": "ожидание",
        "preflop": "префлоп",
        "flop": "флоп",
        "turn": "тёрн",
        "river": "ривер",
        "draw": "обмен карт",
        "second": "второй круг",
        "showdown": "вскрытие",
        "hand-over": "раздача завершена",
    }

    def start(self) -> None:
        mode = str(self.options.get("mode") or "holdem").strip().lower()
        self.mode = mode if mode in POKER_MODE_LABELS else "holdem"
        self.stacks = [self.START_STACK] * self.players
        self.dealer = self.rng.randrange(self.players)
        self.hand_no = 0
        self.street = "idle"
        self.hand_active = False
        self.board: List[str] = []
        self.deck: List[str] = []
        self.muck: List[str] = []
        self.discard_count = 0
        self.hands: List[List[str]] = [[] for _ in range(self.players)]
        self.folded = [False] * self.players
        self.allin = [False] * self.players
        # Места, выбывшие из партии: нулевой стек после завершённой раздачи.
        self.out = [False] * self.players
        self.busts: List[Dict[str, Any]] = []
        self.biggest_pot = 0
        self.bets = [0] * self.players
        self.committed = [0] * self.players
        self.to_act: List[int] = []
        self.draw_queue: List[int] = []
        self.current_bet = 0
        self.min_raise = self.BIG_BLIND
        self.pot = 0
        self.sb: Optional[int] = None
        self.bb: Optional[int] = None
        self.revealed: Dict[int, List[str]] = {}
        self.results: List[Dict[str, Any]] = []
        self.hand_winner: Optional[int] = None
        self.add_log(
            "Покер: %s. Блайнды %d/%d, стек %d."
            % (
                POKER_MODE_LABELS[self.mode],
                self.SMALL_BLIND,
                self.BIG_BLIND,
                self.START_STACK,
            )
        )
        self._new_hand()

    # ------------------------------------------------------------- служебное
    def _commit(self, seat: int, amount: int, bet: bool = True) -> int:
        """Снимает фишки со стека и кладёт их в банк (и в ставку круга)."""

        paid = max(0, min(int(amount), int(self.stacks[seat])))
        if paid <= 0:
            return 0
        self.stacks[seat] -= paid
        self.pot += paid
        self.committed[seat] += paid
        if bet:
            self.bets[seat] += paid
        if self.stacks[seat] <= 0:
            self.allin[seat] = True
        return paid

    def _order_from(self, first: int) -> List[int]:
        result: List[int] = []
        for step in range(self.players):
            seat = (first + step) % self.players
            if self.out[seat] or self.folded[seat] or self.allin[seat]:
                continue
            result.append(seat)
        return result

    def _active(self) -> List[int]:
        """Места, которые ещё в партии (не выбыли)."""

        return [seat for seat in range(self.players) if not self.out[seat]]

    def _next_active(self, seat: int) -> int:
        """Ближайшее активное место после указанного (по кругу)."""

        for step in range(1, self.players + 1):
            candidate = (seat + step) % self.players
            if not self.out[candidate]:
                return candidate
        return seat

    def _order_active(self, first: int) -> List[int]:
        """Активные места, начиная с места сразу после указанного."""

        result: List[int] = []
        seat = first
        for _ in range(self.players):
            seat = self._next_active(seat)
            if seat in result:
                break
            result.append(seat)
        return result

    def _alive(self) -> List[int]:
        return [
            seat
            for seat in range(self.players)
            if not self.folded[seat] and not self.out[seat]
        ]

    def _refresh_turn(self) -> None:
        while self.to_act:
            seat = self.to_act[0]
            if self.out[seat] or self.folded[seat] or self.allin[seat]:
                self.to_act.pop(0)
                continue
            self.turn = seat
            return
        self.turn = None
        self._street_done()

    def _draw_board(self, count: int) -> List[str]:
        cards: List[str] = []
        for _ in range(count):
            if self.deck:
                cards.append(self.deck.pop(0))
        return cards

    def _new_hand(self) -> None:
        active = self._active()
        if len(active) < 2:
            # Играть не с кем: партия завершается победой последнего места.
            self._finish_match(active)
            return
        if self.hand_no > 0:
            self.dealer = self._next_active(self.dealer)
        if self.out[self.dealer]:
            self.dealer = self._next_active(self.dealer)
        self.hand_no += 1
        deck = build_deck(POKER_RANKS)
        self.rng.shuffle(deck)
        self.deck = deck
        self.muck = []
        self.board = []
        self.discard_count = 0
        self.hands = [[] for _ in range(self.players)]
        self.folded = [False] * self.players
        self.allin = [False] * self.players
        self.bets = [0] * self.players
        self.committed = [0] * self.players
        self.to_act = []
        self.draw_queue = []
        self.current_bet = 0
        self.min_raise = self.BIG_BLIND
        self.pot = 0
        self.revealed = {}
        self.results = []
        self.hand_winner = None
        self.winner = None
        self.result = ""
        self.hand_active = True
        self.street = "preflop"
        hole = 4 if self.mode == "omaha" else (self.MAX_DISCARD if self.mode == "draw" else 2)
        order = self._order_active(self.dealer)
        for _ in range(hole):
            for seat in order:
                if self.deck:
                    self.hands[seat].append(self.deck.pop(0))
        if self.mode == "draw":
            self.sb = None
            self.bb = None
            for seat in order:
                self._commit(seat, min(self.ANTE, self.stacks[seat]), bet=False)
            first = order[0]
            self.add_log(
                "Раздача %d: анте %d, дилер %s, первым говорит %s."
                % (self.hand_no, self.ANTE, self.name_of(self.dealer), self.name_of(first))
            )
        else:
            if len(order) == 2:
                # Хедз-ап: дилер ставит малый блайнд и говорит первым на префлопе.
                self.sb = self.dealer
            else:
                self.sb = self._next_active(self.dealer)
            self.bb = self._next_active(self.sb)
            self._commit(self.sb, min(self.SMALL_BLIND, self.stacks[self.sb]))
            self._commit(self.bb, min(self.BIG_BLIND, self.stacks[self.bb]))
            self.current_bet = max(self.bets)
            first = self._next_active(self.bb)
            self.add_log(
                "Раздача %d: дилер %s, малый блайнд %s, большой %s."
                % (
                    self.hand_no,
                    self.name_of(self.dealer),
                    self.name_of(self.sb),
                    self.name_of(self.bb),
                )
            )
        self.to_act = self._order_from(first)
        self.add_log("Улица префлоп. Ход %s." % self.name_of(first))
        self._refresh_turn()

    # --------------------------------------------------------------- торговля
    def _street_done(self) -> None:
        for seat in range(self.players):
            self.bets[seat] = 0
        self.current_bet = 0
        self.min_raise = self.BIG_BLIND
        alive = self._alive()
        if len(alive) <= 1:
            self._award_uncontested(alive[0] if alive else None)
            return
        actors = [seat for seat in alive if not self.allin[seat]]
        if self.street == "preflop":
            if self.mode == "draw":
                self._start_draw()
                return
            self.board.extend(self._draw_board(3))
            self.street = "flop"
            if len(actors) <= 1:
                self.board.extend(self._draw_board(1))
                self.board.extend(self._draw_board(1))
                self._showdown()
                return
        elif self.street == "flop":
            self.board.extend(self._draw_board(1))
            self.street = "turn"
        elif self.street == "turn":
            self.board.extend(self._draw_board(1))
            self.street = "river"
        elif self.street in ("river", "second"):
            self._showdown()
            return
        else:
            self._showdown()
            return
        self.add_log("Улица %s: %s." % (self.street, " ".join(self.board) or "—"))
        self.to_act = self._order_from((self.dealer + 1) % self.players)
        self._refresh_turn()

    def _start_draw(self) -> None:
        self.street = "draw"
        self.draw_queue = []
        for step in range(1, self.players + 1):
            seat = (self.dealer + step) % self.players
            if not self.folded[seat] and not self.out[seat]:
                self.draw_queue.append(seat)
        self.turn = None
        self.add_log("Обмен карт: каждый может заменить до %d карт." % self.MAX_DISCARD)
        if not self.draw_queue:
            self._showdown()
            return
        self._next_draw()

    def _next_draw(self) -> None:
        while self.draw_queue:
            seat = self.draw_queue.pop(0)
            if self.folded[seat] or self.out[seat]:
                continue
            self.turn = seat
            return
        self.turn = None
        alive = self._alive()
        actors = [seat for seat in alive if not self.allin[seat]]
        if len(alive) <= 1 or len(actors) <= 1:
            self._showdown()
            return
        self.street = "second"
        self.bets = [0] * self.players
        self.current_bet = 0
        self.min_raise = self.BIG_BLIND
        self.to_act = self._order_from((self.dealer + 1) % self.players)
        self.add_log("Второй круг торгов.")
        self._refresh_turn()

    def _award_uncontested(self, seat: Optional[int]) -> None:
        amount = self.pot
        self.pot = 0
        self.street = "hand-over"
        self.hand_active = False
        self.turn = None
        self.to_act = []
        self.draw_queue = []
        self.revealed = {}
        self.hand_winner = seat
        self.results = []
        if seat is not None and amount > 0:
            self.stacks[seat] += amount
            self.add_log("%s забирает банк %d — все спасовали." % (self.name_of(seat), amount))
            self.result = "%s забирает банк %d без вскрытия." % (self.name_of(seat), amount)
        else:
            self.result = "Банк не разыгран."
        self.biggest_pot = max(self.biggest_pot, int(amount))
        # Раздача закончилась: только теперь нулевые стеки считаются выбыванием.
        self._settle_busts()

    def _settle_busts(self) -> None:
        """Помечает выбывшими места с нулевым стеком после раздачи.

        Вызывается только по завершении раздачи (банк разыгран или вскрытие):
        олл-ин с нулевым стеком доигрывает раздачу и выбывает лишь после неё.
        """

        busted = False
        for seat in range(self.players):
            if self.out[seat] or self.stacks[seat] > 0:
                continue
            self.out[seat] = True
            self.allin[seat] = False
            self.bets[seat] = 0
            # Карты выбывшего уходят в отбой: место больше не играет.
            self.muck.extend(self.hands[seat])
            self.hands[seat] = []
            self.busts.append(
                {
                    "seat": seat,
                    "status": "defeat",
                    "reason": self.BUST_REASON,
                    "hand": int(self.hand_no),
                }
            )
            self.add_log(
                "%s выбывает: %s (раздача %d)."
                % (self.name_of(seat), self.BUST_REASON, self.hand_no)
            )
            busted = True
        if busted:
            active = self._active()
            if len(active) < 2:
                self._finish_match(active)

    def _finish_match(self, active: Optional[List[int]] = None) -> None:
        """Завершает партию, когда за столом остался один игрок (или никого)."""

        if self.finished:
            return
        seats = self._active() if active is None else list(active)
        winner = seats[0] if len(seats) == 1 else None
        self.hand_active = False
        self.turn = None
        self.to_act = []
        self.draw_queue = []
        if winner is not None:
            text = "%s побеждает: у соперников закончились фишки." % self.name_of(winner)
        else:
            text = "Партия завершена: фишки закончились у всех."
        self.finish(winner, text)

    def _showdown(self) -> None:
        self.street = "showdown"
        self.hand_active = False
        self.turn = None
        self.to_act = []
        self.draw_queue = []
        alive = self._alive()
        details: Dict[int, Tuple[int, List[str]]] = {}
        for seat in alive:
            details[seat] = poker_best_hand(self.hands[seat], self.board, self.mode)
        payouts = {seat: 0 for seat in range(self.players)}
        levels = sorted(
            {self.committed[seat] for seat in range(self.players) if self.committed[seat] > 0}
        )
        pot_before = self.pot
        prev = 0
        for level in levels:
            amount = 0
            for seat in range(self.players):
                amount += max(0, min(self.committed[seat], level) - min(self.committed[seat], prev))
            prev = level
            if amount <= 0:
                continue
            eligible = [seat for seat in alive if self.committed[seat] >= level]
            if not eligible:
                eligible = list(alive)
            if not eligible:
                continue
            best = max(details[seat][0] for seat in eligible)
            winners = [seat for seat in eligible if details[seat][0] == best]
            share = amount // len(winners)
            rest = amount - share * len(winners)
            order = sorted(winners, key=lambda seat: (seat - self.dealer - 1) % self.players)
            for seat in winners:
                payouts[seat] += share
            if rest:
                payouts[order[0]] += rest
        leftover = pot_before - sum(payouts.values())
        if leftover > 0 and alive:
            best = max(details[seat][0] for seat in alive)
            winners = [seat for seat in alive if details[seat][0] == best]
            payouts[winners[0]] += leftover
        for seat, amount in payouts.items():
            if amount > 0:
                self.stacks[seat] += amount
        self.pot = 0
        self.revealed = {seat: list(self.hands[seat]) for seat in alive}
        self.results = []
        for seat in alive:
            score, best_cards = details[seat]
            self.results.append(
                {
                    "seat": seat,
                    "hole": list(self.hands[seat]),
                    "best": list(best_cards),
                    "category": poker_category_name(score) if score else "—",
                    "score": int(score),
                    "won": int(payouts[seat]),
                }
            )
            self.add_log(
                "%s: %s%s"
                % (
                    self.name_of(seat),
                    poker_category_name(score) if score else "—",
                    " · +%d" % payouts[seat] if payouts[seat] else "",
                )
            )
        winners = [seat for seat in alive if payouts[seat] > 0]
        self.hand_winner = winners[0] if winners else None
        if len(winners) == 1:
            self.result = "Банк %d забирает %s (%s)." % (
                pot_before,
                self.name_of(winners[0]),
                poker_category_name(details[winners[0]][0]) if details[winners[0]][0] else "—",
            )
        elif winners:
            self.result = "Банк %d делится: %s." % (
                pot_before,
                ", ".join(self.name_of(seat) for seat in winners),
            )
        else:
            self.result = "Банк %d не разыгран." % pot_before
        self.add_log(self.result)
        self.biggest_pot = max(self.biggest_pot, int(pot_before))
        # Вскрытие закончилось: обнулившиеся стеки выбывают из партии.
        self._settle_busts()

    # ------------------------------------------------------------------ ходы
    def _need_turn(self, seat: int) -> None:
        if not self.hand_active:
            raise GameError("Раздача завершена")
        if self.folded[seat]:
            raise GameError("Вы уже сбросили карты")
        if self.allin[seat]:
            raise GameError("Вы в олл-ине")
        if self.turn != seat:
            raise GameError("Сейчас не ваш ход")

    def _need_draw(self, seat: int) -> None:
        """Обмен карт доступен и после олл-ина — ставок там уже нет."""

        if not self.hand_active:
            raise GameError("Раздача завершена")
        if self.folded[seat]:
            raise GameError("Вы уже сбросили карты")
        if self.turn != seat:
            raise GameError("Сейчас не ваша очередь менять карты")

    def act(self, seat: int, action: Dict[str, Any]) -> None:
        if not isinstance(action, dict) or not action:
            raise GameError("Пустое действие")
        if not 0 <= seat < self.players:
            raise GameError("Нет такого места")
        if self.finished:
            raise GameError("Партия завершена — начните новую")
        if action.get("buyin"):
            # Докупки нет: нулевой стек означает выбывание из партии.
            raise GameError("Докупка отключена: при нуле фишек игрок выбывает")
        if self.out[seat]:
            raise GameError("Вы выбыли: %s" % self.BUST_REASON)
        if action.get("next-hand") or action.get("nextHand"):
            if self.hand_active:
                raise GameError("Сначала доиграйте раздачу")
            self._new_hand()
            return
        if not self.hand_active:
            raise GameError("Раздача завершена — начните новую")
        if self.street == "draw":
            self._need_draw(seat)
            self._draw_action(seat, action)
            return
        self._need_turn(seat)
        self._bet_action(seat, action)

    def _bet_action(self, seat: int, action: Dict[str, Any]) -> None:
        to_call = max(0, self.current_bet - self.bets[seat])
        if action.get("fold"):
            self.folded[seat] = True
            self.to_act = [item for item in self.to_act if item != seat]
            self.add_log("%s: пас." % self.name_of(seat))
        elif action.get("allin"):
            if self.stacks[seat] <= 0:
                raise GameError("Фишек не осталось")
            paid = self._commit(seat, self.stacks[seat])
            if self.bets[seat] > self.current_bet:
                diff = self.bets[seat] - self.current_bet
                self.current_bet = self.bets[seat]
                if diff >= self.min_raise:
                    self.min_raise = diff
                self.to_act = [
                    item
                    for item in self._order_from((seat + 1) % self.players)
                    if item != seat
                ]
            else:
                self.to_act = [item for item in self.to_act if item != seat]
            self.add_log("%s: олл-ин %d." % (self.name_of(seat), paid))
        elif "raise" in action or "bet" in action:
            raw = action.get("raise", action.get("bet"))
            try:
                target = int(raw)
            except (TypeError, ValueError):
                raise GameError("Некорректная ставка")
            max_total = self.bets[seat] + self.stacks[seat]
            if target > max_total:
                target = max_total
            min_total = self.current_bet + self.min_raise
            if target < min_total and target < max_total:
                raise GameError("Минимальная ставка: %d" % min_total)
            if target <= self.current_bet:
                raise GameError("Ставка должна быть больше текущей")
            self._commit(seat, target - self.bets[seat])
            diff = self.bets[seat] - self.current_bet
            self.current_bet = self.bets[seat]
            if diff >= self.min_raise:
                self.min_raise = diff
            self.to_act = [
                item for item in self._order_from((seat + 1) % self.players) if item != seat
            ]
            self.add_log("%s: рейз до %d." % (self.name_of(seat), self.bets[seat]))
        elif action.get("check"):
            if to_call > 0:
                raise GameError("Чек невозможен: нужно уравнять %d" % to_call)
            self.to_act = [item for item in self.to_act if item != seat]
            self.add_log("%s: чек." % self.name_of(seat))
        else:
            if to_call <= 0:
                self.to_act = [item for item in self.to_act if item != seat]
                self.add_log("%s: чек." % self.name_of(seat))
            else:
                paid = self._commit(seat, to_call)
                self.to_act = [item for item in self.to_act if item != seat]
                self.add_log("%s: колл %d." % (self.name_of(seat), paid))
        alive = self._alive()
        if len(alive) <= 1:
            self._award_uncontested(alive[0] if alive else None)
            return
        self.turn = None
        self._refresh_turn()

    def _draw_action(self, seat: int, action: Dict[str, Any]) -> None:
        if "draw" not in action:
            raise GameError("Укажите, какие карты менять")
        raw = action.get("draw")
        if not isinstance(raw, (list, tuple)):
            raise GameError("Нужен список карт для обмена")
        hand = self.hands[seat]
        picked = set()
        for item in raw:
            try:
                index = int(item)
            except (TypeError, ValueError):
                raise GameError("Некорректный номер карты")
            if not 0 <= index < len(hand):
                raise GameError("Такой карты нет в руке")
            picked.add(index)
        if len(picked) > self.MAX_DISCARD:
            raise GameError("Менять можно не больше %d карт" % self.MAX_DISCARD)
        removed = [card for index, card in enumerate(hand) if index in picked]
        keep = [card for index, card in enumerate(hand) if index not in picked]
        drawn = 0
        for _ in removed:
            if not self.deck and self.muck:
                # Колода пуста (стол на 7–8 мест): сброшенные карты прошлых
                # обменов тасуются и возвращаются в игру, рука остаётся полной.
                recycled = list(self.muck)
                self.muck = []
                self.rng.shuffle(recycled)
                self.deck = recycled
            if self.deck:
                keep.append(self.deck.pop(0))
                drawn += 1
        # Свои сброшенные карты уходят в отбой только после добора, чтобы
        # игрок не мог получить обратно ту же карту в этом же обмене.
        self.muck.extend(removed)
        self.hands[seat] = keep
        self.discard_count += len(removed)
        if drawn < len(removed):
            self.add_log(
                "%s меняет %d карт (в колоде нашлось %d)."
                % (self.name_of(seat), len(removed), drawn)
            )
        else:
            self.add_log("%s меняет %d карт." % (self.name_of(seat), len(removed)))
        self.turn = None
        self._next_draw()

    # ------------------------------------------------------------------ вид
    def public(self, seat: Optional[int]) -> Dict[str, Any]:
        viewer = -1 if seat is None else int(seat)
        hand = list(self.hands[viewer]) if 0 <= viewer < self.players else []
        rivals: List[Dict[str, Any]] = []
        for index in range(self.players):
            if index == viewer:
                continue
            shown = self.revealed.get(index) or []
            rivals.append(
                {
                    "seat": index,
                    "count": len(self.hands[index]),
                    "folded": bool(self.folded[index]),
                    "allin": bool(self.allin[index]),
                    "out": bool(self.out[index]),
                    "revealed": list(shown),
                    "bet": int(self.bets[index]),
                    "stack": int(self.stacks[index]),
                }
            )
        you_out = bool(0 <= viewer < self.players and self.out[viewer])
        can_act = bool(
            self.hand_active
            and viewer >= 0
            and self.turn == viewer
            and not self.folded[viewer]
            and not self.allin[viewer]
            and not you_out
        )
        to_call = 0
        if 0 <= viewer < self.players and not self.folded[viewer]:
            to_call = max(0, self.current_bet - self.bets[viewer])
        max_raise = 0
        if 0 <= viewer < self.players:
            max_raise = int(self.bets[viewer] + self.stacks[viewer])
        min_raise = int(self.current_bet + self.min_raise) if 0 <= viewer < self.players else 0
        if min_raise > max_raise:
            min_raise = max_raise
        data = self.base_public(seat)
        data.update(
            {
                "mode": self.mode,
                "modeLabel": POKER_MODE_LABELS[self.mode],
                "street": self.street,
                "streetLabel": self.STREET_LABELS.get(self.street, self.street),
                "handActive": self.hand_active,
                "handNo": self.hand_no,
                "board": list(self.board),
                "deckLeft": len(self.deck),
                "discardCount": self.discard_count,
                "pot": int(self.pot),
                "stacks": [int(item) for item in self.stacks],
                "bets": [int(item) for item in self.bets],
                "committed": [int(item) for item in self.committed],
                "folded": list(self.folded),
                "allin": list(self.allin),
                "hand": hand,
                "handCount": len(hand),
                "rivals": rivals,
                "dealer": self.dealer,
                "sb": self.sb,
                "bb": self.bb,
                "blinds": {"sb": self.SMALL_BLIND, "bb": self.BIG_BLIND},
                "ante": self.ANTE,
                "startStack": self.START_STACK,
                "currentBet": int(self.current_bet),
                "minRaise": min_raise,
                "maxRaise": max_raise,
                "toCall": int(to_call),
                "canAct": can_act,
                "canCheck": bool(can_act and to_call == 0),
                "canRaise": bool(can_act and max_raise > self.current_bet),
                "canAllin": bool(can_act and max_raise > self.current_bet),
                "canDraw": bool(
                    self.street == "draw"
                    and self.turn == viewer
                    and viewer >= 0
                    and not you_out
                ),
                "drawMax": int(min(self.MAX_DISCARD, len(hand))),
                "canNext": bool(
                    not self.finished
                    and not self.hand_active
                    and self.street in ("showdown", "hand-over")
                    and not you_out
                ),
                # Докупка отключена: нулевой стек — это выбывание.
                "canBuyin": False,
                "out": list(self.out),
                "youOut": you_out,
                "busts": [dict(item) for item in self.busts],
                "bustReason": self.BUST_REASON,
                "biggestPot": int(self.biggest_pot),
                "stats": {
                    "hands": int(self.hand_no),
                    "biggestPot": int(self.biggest_pot),
                    "seats": int(self.players),
                    "activeSeats": len(self._active()),
                },
                "results": [dict(item) for item in self.results],
                "revealed": {str(key): list(value) for key, value in self.revealed.items()},
                "handWinner": self.hand_winner,
            }
        )
        return data

    # -------------------------------------------------------------------- бот
    def _to_call(self, seat: int) -> int:
        return max(0, self.current_bet - self.bets[seat])

    def _preflop_strength(self, seat: int) -> float:
        hand = self.hands[seat]
        if not hand:
            return 0.0
        values = sorted((poker_rank_value(card) for card in hand), reverse=True)
        suits = [split_card(card)[1] for card in hand]
        high = values[0] / 14.0
        pair = 0.0
        if len(set(values)) < len(values):
            pair = 0.25 + values[0] / 40.0
        suited = 0.06 if len(set(suits)) == 1 else 0.0
        gap = abs(values[0] - values[1]) if len(values) > 1 else 13
        connected = 0.07 if gap <= 2 else 0.0
        return min(1.0, 0.16 + high * 0.5 + pair + suited + connected)

    def _strength(self, seat: int) -> float:
        hand = self.hands[seat]
        if not hand:
            return 0.0
        if self.mode == "draw" and len(hand) == 5:
            return min(1.0, 0.14 + poker_category(poker_score5(hand)) * 0.1)
        if not self.board:
            return self._preflop_strength(seat)
        score = poker_best_score(hand, self.board, self.mode)
        return min(1.0, 0.1 + poker_category(score) * 0.11)

    def _equity(self, seat: int, samples: int = 32) -> float:
        """Доля побед против случайных рук — оценка для сложного бота."""

        hand = self.hands[seat]
        if not hand:
            return 0.0
        opponents = [item for item in self._alive() if item != seat]
        if not opponents:
            return 1.0
        if self.mode == "draw" and len(hand) != 5:
            return 0.5
        hole_len = 4 if self.mode == "omaha" else (2 if self.mode == "holdem" else 5)
        board = list(self.board) if self.mode != "draw" else []
        need_board = max(0, 5 - len(board)) if self.mode != "draw" else 0
        deck = list(self.deck)
        if len(deck) < need_board + hole_len * len(opponents):
            return 0.5
        score = 0.0
        for _ in range(max(1, samples)):
            self.rng.shuffle(deck)
            cursor = 0
            full_board = list(board)
            if need_board:
                full_board += deck[cursor : cursor + need_board]
                cursor += need_board
            if self.mode == "draw":
                own = poker_score5(hand)
            else:
                own = poker_best_score(hand, full_board, self.mode)
            best = own
            winners = 1
            for _other in opponents:
                other_hand = deck[cursor : cursor + hole_len]
                cursor += hole_len
                if self.mode == "draw":
                    if len(other_hand) != 5:
                        continue
                    value = poker_score5(other_hand)
                else:
                    value = poker_best_score(other_hand, full_board, self.mode)
                if value > best:
                    best = value
                    winners = 1
                elif value == best:
                    winners += 1
            if own == best:
                score += 1.0 / winners
        return score / max(1, samples)

    def _raise_target(self, seat: int, fraction: float) -> Optional[int]:
        max_total = int(self.bets[seat] + self.stacks[seat])
        if max_total <= self.current_bet:
            return None
        min_total = int(self.current_bet + self.min_raise)
        if max_total < min_total:
            return max_total
        pot = self.pot + self._to_call(seat)
        target = self.current_bet + max(self.min_raise, int(pot * fraction))
        return max(min_total, min(target, max_total))

    def _draw_discard(self, seat: int) -> List[int]:
        hand = self.hands[seat]
        if len(hand) < 5:
            return []
        values = [poker_rank_value(card) for card in hand]
        suits = [split_card(card)[1] for card in hand]
        keep = set()
        counts: Dict[int, List[int]] = {}
        for index, value in enumerate(values):
            counts.setdefault(value, []).append(index)
        for indexes in counts.values():
            if len(indexes) >= 2:
                keep.update(indexes)
        suit_counts: Dict[str, List[int]] = {}
        for index, suit in enumerate(suits):
            suit_counts.setdefault(suit, []).append(index)
        for indexes in suit_counts.values():
            if len(indexes) == 4:
                keep.update(indexes)
        for low in range(2, 11):
            window = [index for index, value in enumerate(values) if low <= value <= low + 4]
            if len({values[index] for index in window}) >= 4:
                keep.update(window)
        if not keep:
            order = sorted(range(len(hand)), key=lambda idx: values[idx], reverse=True)
            keep = set(order[:2])
        discard = [index for index in range(len(hand)) if index not in keep]
        limit = min(self.MAX_DISCARD, len(self.deck))
        if limit <= 0:
            return []
        return discard[:limit]

    def _discard_choice(self, seat: int) -> List[int]:
        hand = self.hands[seat]
        if not hand:
            return []
        if self.bot_level(seat) == "easy":
            limit = min(3, len(hand), len(self.deck))
            if limit <= 0:
                return []
            count = self.rng.randrange(0, limit + 1)
            order = sorted(range(len(hand)), key=lambda idx: poker_rank_value(hand[idx]))
            return order[:count]
        return self._draw_discard(seat)

    def _hand_over_actor(self) -> Optional[int]:
        if self.finished:
            return None
        # В смешанной игре новую раздачу начинает человек — бот не торопит.
        # Выбывшие места (в том числе отключившийся человек) не считаются.
        active = self._active()
        if any(not self.seats[seat]["bot"] for seat in active):
            return None
        for step in range(self.players):
            seat = (self.dealer + step) % self.players
            if self.out[seat]:
                continue
            return seat
        return None

    def bot_action(self, seat: int) -> Optional[Dict[str, Any]]:
        if not 0 <= seat < self.players:
            return None
        if self.finished or self.out[seat]:
            return None
        if self.street in ("showdown", "hand-over"):
            actor = self._hand_over_actor()
            if actor != seat:
                return None
            return {"next-hand": True}
        if self.street == "draw":
            if self.turn != seat:
                return None
            return {"draw": self._discard_choice(seat)}
        if not self.hand_active or self.turn != seat:
            return None
        level = self.bot_level(seat)
        to_call = self._to_call(seat)
        pot = self.pot + to_call
        if level == "easy":
            if to_call > 0:
                if self.rng.random() < 0.3:
                    return {"fold": True}
                if self.rng.random() < 0.12:
                    target = self._raise_target(seat, 0.5)
                    if target:
                        return {"raise": target}
                return {"call": True}
            if self.rng.random() < 0.15:
                target = self._raise_target(seat, 0.5)
                if target:
                    return {"raise": target}
            return {"check": True}
        if level == "hard":
            samples = 16 if self.mode == "omaha" else 28
            equity = self._equity(seat, samples)
            odds = to_call / float(pot) if to_call and pot else 0.0
            if to_call > 0:
                if equity < odds * 0.85 and equity < 0.36:
                    return {"fold": True}
                if equity > 0.62 or (equity > 0.48 and self.rng.random() < 0.35):
                    target = self._raise_target(seat, 0.7 if equity > 0.74 else 0.5)
                    if target:
                        return {"raise": target}
                return {"call": True}
            if equity > 0.58 or (equity > 0.38 and self.rng.random() < 0.32):
                target = self._raise_target(seat, 0.6)
                if target:
                    return {"raise": target}
            return {"check": True}
        strength = self._strength(seat)
        odds = to_call / float(pot) if to_call and pot else 0.0
        if to_call > 0:
            if to_call > self.BIG_BLIND and strength < max(0.24, odds * 0.9):
                return {"fold": True}
            if strength > 0.68 or (strength > 0.5 and self.rng.random() < 0.25):
                target = self._raise_target(seat, 0.55)
                if target:
                    return {"raise": target}
            return {"call": True}
        if strength > 0.62 or (strength > 0.42 and self.rng.random() < 0.2):
            target = self._raise_target(seat, 0.5)
            if target:
                return {"raise": target}
        return {"check": True}


GAMES: List[Dict[str, Any]] = [
    {
        "id": "tictactoe",
        "title": "Крестики-нолики",
        "tagline": "Три в ряд на поле 3×3 или пять в ряд на 10×10",
        "min": 2,
        "max": 2,
        "options": [
            {
                "key": "size",
                "label": "Поле",
                "type": "select",
                "default": "3",
                "choices": [
                    {"value": "3", "label": "3×3 — три в ряд"},
                    {"value": "10", "label": "10×10 — пять в ряд"},
                ],
            }
        ],
    },
    {
        "id": "chess",
        "title": "Шахматы",
        "tagline": "Классика с подсказками легальных ходов и ботом",
        "min": 2,
        "max": 2,
        "options": [],
    },
    {
        "id": "checkers",
        "title": "Шашки",
        "tagline": "Русские шашки: обязательное взятие и цепочки",
        "min": 2,
        "max": 2,
        "options": [],
    },
    {
        "id": "backgammon",
        "title": "Нарды",
        "tagline": "Длинные и короткие, кубики и выбивание",
        "min": 2,
        "max": 2,
        "options": [
            {
                "key": "variant",
                "label": "Вариант",
                "type": "select",
                "default": "long",
                "choices": [
                    {"value": "long", "label": "Длинные"},
                    {"value": "short", "label": "Короткие"},
                ],
            }
        ],
    },
    {
        "id": "battleship",
        "title": "Морской бой",
        "tagline": "10 кораблей: расстановка вручную или авто",
        "min": 2,
        "max": 2,
        "options": [],
    },
    {
        "id": "durak",
        "title": "Дурак",
        "tagline": "Подкидной или переводной: 36 карт на 2–4, 52 на 5–6",
        "min": 2,
        "max": 6,
        "options": [
            {
                "key": "mode",
                "label": "Правила",
                "type": "select",
                "default": "podkidnoy",
                "choices": [
                    {"value": "podkidnoy", "label": "Подкидной"},
                    {"value": "transfer", "label": "Переводной"},
                ],
            }
        ],
    },
    {
        "id": "cvetosbros",
        "title": "Цветосброс",
        "tagline": "108 карт: «+2», «+4», заворот и крик «Последняя!»",
        "min": 2,
        "max": 8,
        "options": [],
    },
    {
        "id": "kozel",
        "title": "Козёл",
        "tagline": "54 карты с джокерами, сменный козырь и штрафные «глазки» до 12",
        "min": 2,
        "max": 4,
        "options": [
            {
                "key": "target",
                "label": "Игра до",
                "type": "select",
                "default": "12",
                "choices": [
                    {"value": "8", "label": "8 штрафных"},
                    {"value": "12", "label": "12 штрафных"},
                    {"value": "16", "label": "16 штрафных"},
                ],
            },
            {
                "key": "jokerTrump",
                "label": "Джокер в козыре",
                "type": "select",
                "default": "color",
                "choices": [
                    {"value": "color", "label": "Козырь — цвет джокера"},
                    {"value": "next", "label": "Козырь — следующая карта"},
                ],
            },
        ],
    },
    {
        "id": "poker",
        "title": "Покер",
        "tagline": "Холдем, омаха и 5-card draw: до 8 мест, блайнды, торги и банк",
        "min": 2,
        "max": 8,
        "options": [
            {
                "key": "mode",
                "label": "Режим",
                "type": "select",
                "default": "holdem",
                "choices": [
                    {"value": "holdem", "label": "Техасский холдем"},
                    {"value": "omaha", "label": "Омаха"},
                    {"value": "draw", "label": "5-Card Draw"},
                ],
            }
        ],
    },
]

GAME_CLASSES: Dict[str, type] = {
    "tictactoe": TicTacToe,
    "chess": Chess,
    "checkers": Checkers,
    "backgammon": Backgammon,
    "battleship": Battleship,
    "durak": Durak,
    "cvetosbros": Cvetosbros,
    "kozel": Kozel,
    "poker": Poker,
}


def catalog() -> List[Dict[str, Any]]:
    """Каталог игр для стартового экрана (копия, чтобы UI не менял исходник)."""

    return [
        {
            "id": item["id"],
            "title": item["title"],
            "tagline": item["tagline"],
            "min": item["min"],
            "max": item["max"],
            "options": [dict(option) for option in item["options"]],
        }
        for item in GAMES
    ]


def find_game(game_id: str) -> Optional[Dict[str, Any]]:
    key = str(game_id or "").strip().lower()
    for item in GAMES:
        if item["id"] == key:
            return dict(item)
    return None


def create_game(
    game_id: str,
    options: Optional[Dict[str, Any]],
    seats: Sequence[Dict[str, Any]],
) -> BaseGame:
    key = str(game_id or "").strip().lower()
    cls = GAME_CLASSES.get(key)
    if cls is None:
        raise GameError("Неизвестная игра: %s" % (game_id or "?"))
    return cls(options, seats)


def serialize(game: BaseGame, seat: Optional[int]) -> Dict[str, Any]:
    """Состояние стола для конкретного места (чужие закрытые карты скрыты)."""

    return game.public(seat)




















