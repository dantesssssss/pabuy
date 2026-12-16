"""The thank-yous a member can send whoever ticked items off, one picked at random.

Add or change phrases here, one per language. A phrase is shown by its position, so add
new ones at the end. Phrases users suggest and the admin approves are numbered on from
``APPROVED_PHRASES_FROM``, so adding one here does not move them.
"""

# Where approved phrases' numbers start: the file stays below it.
APPROVED_PHRASES_FROM = 1000

THANK_YOU_PHRASES: tuple[str, ...] = (
    "Thank you!",
    "Dziękuję!",
    "Дякую!",
    "Danke!",
    "Merci !",
    "¡Gracias!",
    "Grazie!",
    "Obrigado!",
    "Dank je wel!",
    "Děkuji!",
    "Ďakujem!",
    "Ačiū!",
    "Paldies!",
    "Aitäh!",
    "Kiitos!",
    "Tack!",
    "Takk!",
    "Tak!",
    "Takk fyrir!",
    "Köszönöm!",
    "Mulțumesc!",
    "Благодаря!",
    "Хвала!",
    "Hvala!",
    "Благодарам!",
    "Faleminderit!",
    "Grazzi!",
    "Go raibh maith agat!",
    "Ευχαριστώ!",
    "Teşekkürler!",
    "მადლობა!",
    "Շնորհակալություն!",
    "Təşəkkür edirəm!",
    "Рахмет!",
    "Rahmat!",
    "Баярлалаа!",
    "ありがとう!",
    "감사합니다!",
    "谢谢!",
    "धन्यवाद!",
    "ขอบคุณ!",
    "Cảm ơn!",
    "Terima kasih!",
    "Salamat!",
    "شكرًا!",
    "תודה!",
    "Asante!",
    "Спасибо!",
)
