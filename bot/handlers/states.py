from aiogram.fsm.state import State, StatesGroup


class SearchForm(StatesGroup):
    waiting_query = State()


class FilterForm(StatesGroup):
    waiting_budget = State()


class AlertForm(StatesGroup):
    waiting_price = State()


class AdminAddProvider(StatesGroup):
    waiting_text = State()


class AdminAddTariff(StatesGroup):
    waiting_text = State()


class AdminRefLink(StatesGroup):
    waiting_text = State()


class AdminFeedUrl(StatesGroup):
    waiting_text = State()


class AdminImport(StatesGroup):
    waiting_file = State()


class AdminRates(StatesGroup):
    waiting_text = State()
