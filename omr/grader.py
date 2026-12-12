def grade_answers(student_answers, answer_key):
    """student_answers: list of 'A'-'E' or '' ; answer_key: list. Returns counts."""
    total = len(answer_key)
    correct = sum(1 for a, k in zip(student_answers, answer_key) if a and k and a == k)
    unanswered = sum(1 for a in student_answers if not a)
    pct = round(correct / total * 100, 2) if total else 0.0
    return {'score': correct, 'correct': correct, 'incorrect': total - correct - unanswered,
            'unanswered': unanswered, 'total': total, 'percentage': pct}
