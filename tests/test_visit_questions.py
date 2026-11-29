from server.analysis import analyze_visit, answer_question


def visit(*lines):
    turns = [{"turn_id": f"t{index}", "role": role, "text": text}
             for index, (role, text) in enumerate(lines, 1)]
    return analyze_visit({"visit_id": "visit", "region": "snt-leningrad", "shift_date": "2026-11-29"}, turns)


def assert_quotes(answer, analysis, *ids):
    assert [entry["turn_id"] for entry in answer["evidence"]] == list(ids)
    turns = {turn["turn_id"]: turn["text"] for turn in analysis["transcript"]}
    assert all(entry["quote"] == turns[entry["turn_id"]] for entry in answer["evidence"])


def test_decision_and_next_step_cite_distinct_speakers():
    analysis = visit(("seller", "Здравствуйте. Могу позвонить завтра и согласовать время визита."),
                     ("customer", "Да, оформите заявку. Спасибо."))
    result = answer_question(analysis, "Чем закончился визит?")
    assert not result["insufficient_data"] and "заявки" in result["answer"]
    assert_quotes(result, analysis, "t2")
    result = answer_question(analysis, "Какой следующий шаг по заявке?")
    assert not result["insufficient_data"] and "следующий шаг" in result["answer"]
    assert_quotes(result, analysis, "t1")


def test_follow_through_cites_explicit_verification_instead_of_goodbye():
    analysis = visit(("seller", "Записал заявку на проверку технической возможности. Ожидайте звонка."),
                     ("seller", "Всего доброго!"))
    result = answer_question(analysis, "Какой следующий шаг предложил продавец?")
    assert not result["insufficient_data"]
    assert_quotes(result, analysis, "t1")
    result = answer_question(visit(("seller", "Давайте сопоставим цены. Спасибо за обращение.")), "Что делать после визита?")
    assert result["insufficient_data"] and not result["evidence"]


def test_refusal_has_only_customers_actual_reason():
    finished = visit(("customer", "Не буду подключаться, потому что интернет уже есть."))
    result = answer_question(finished, "Какова причина отказа?")
    assert not result["insufficient_data"]
    assert_quotes(result, finished, "t1")
    unexplained = visit(("seller", "Может быть, Вам дорого."), ("customer", "Не буду подключаться."))
    result = answer_question(unexplained, "Почему клиент отказался?")
    assert result["insufficient_data"]
    assert_quotes(result, unexplained, "t2")


def test_price_questions_preserve_term_payment_type_and_source_evidence():
    analysis = visit(("seller", "Кантри на 30 дней стоит 2800 ₽."),
                     ("seller", "Кантри Pro на 90 дней стоит 6300 ₽ разово."),
                     ("seller", "Кантри Pro при оплате на 90 дней в среднем 2100 ₽ в месяц."),
                     ("seller", "Кантри Pro на 90 дней; подключение разово 1000 ₽."))
    for query, amount, ids in [
        ("Сколько стоит тариф Кантри Pro на 3 месяца?", "6300 ₽", ("t2", "t3")),
        ("Сколько в месяц по Кантри Pro при оплате на 90 дней?", "2100 ₽", ("t3",)),
        ("Сколько стоит подключение на 90 дней?", "1000 ₽", ("t4",)),
    ]:
        result = answer_question(analysis, query)
        assert amount in result["answer"] and not result["insufficient_data"]
        assert_quotes(result, analysis, *ids)

    for question in ("Сколько стоит тариф Кантри Pro на год?", "Сколько стоит тариф «Гигабит»?",
                     "Сколько стоит Кантри 1600?", "Какая была цена в соседнем визите?"):
        result = answer_question(analysis, question)
        assert result["insufficient_data"]
        assert_quotes(result, analysis)


def test_corrected_price_cites_original_and_update():
    analysis = visit(("seller", "Кантри на 90 дней стоит 4500 ₽."),
                     ("seller", "Поправлюсь: Кантри на 90 дней стоит 4800 ₽."))
    analysis["price_checks"][0]["quote"] = "Не совпадает с репликой"
    result = answer_question(analysis, "Где продавец исправил цену?")
    assert "исправил" in result["answer"]
    assert_quotes(result, analysis, "t1", "t2")


def test_equipment_and_seasonality_distinguish_discussion_from_confirmation():
    analysis = visit(("customer", "А можно заморозить тариф зимой?"),
                     ("seller", "Сезонные условия нужно проверить по адресу."),
                     ("seller", "Можно использовать свой роутер, если он подходит."),
                     ("seller", "Роутер обсудим позже, а подключение стоит 1000 ₽."))
    seasonal = answer_question(analysis, "Какие условия заморозки обсуждались?")
    assert seasonal["insufficient_data"] and "проверки по адресу" in seasonal["answer"]
    assert_quotes(seasonal, analysis, "t1", "t2")
    equipment = answer_question(analysis, "Можно ли использовать свой роутер?")
    assert not equipment["insufficient_data"]
    assert_quotes(equipment, analysis, "t3")
    for query in ("Какой серийный номер роутера?", "Какую модель роутера назвали?", "Сколько стоил роутер?"):
        result = answer_question(analysis, query)
        assert result["insufficient_data"]
        assert_quotes(result, analysis)

    priced = visit(("seller", "Аренда роутера стоит 150 ₽ в месяц."))
    result = answer_question(priced, "Сколько стоил роутер?")
    assert not result["insufficient_data"]
    assert_quotes(result, priced, "t1")
