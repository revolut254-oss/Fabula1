"""Regression cases for alternate first pages; all example contacts are fictional."""
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import subprocess
import pymupdf as fitz

from pdf_to_xml import fields_from_text, build_passport, extract_pdf, should_stop_form_ocr

WEB1 = """От: support@example.org
Кому: department@example.org
Тема: Обращение [123456]
Заполнена меб-форма интернет-обращения
Фамилия
ЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖ
Примерова
Имя
ЖЖЖЖЖЖЖЖЖЖЖ ЖЖ ЖЖ ЖЖ KEK KA KEK .
Анна
Отчество
*******************
Ивановна
Регион проживания
*******************
Московская область
Регион происшествия
*******************
Тверская область
Способ получения ответа
*******************
В электронной форме
E-mail
TR RR OK oR oR RR oR a ok жж жж
о Следственный комитет Российской Федерации
[№ страницы ] Дата 01.01.2026
№ГРСК-11111-26/
"""
WEB2 = """Anna.Example@example.org : ; : .
Индекс |
ыы ыы -
Почтовый адрес
ЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖ
Род занятий .
ЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖ
Юрист
|Р-адрес:
*******************
192.0.2.1
Обращение
*******************
Прошу рассмотреть вопрос.
Фамилия: Другая
E-mail: other@example.org
Телефон: +7 900 000 00 01
Письмо сгенерировано автоматически.
[№ страницы ]
"""
PRES = """Управление Президента РФ по работе с обращениями граждан и организаций [ИИ И
12345
Обращение Ne 123456 от 01.11.2026 АДМИНИСТРАЦИЯ
Куда поступило: в Администрацию Президента РФ
Адресат: Президент РФ
С ОБРАЩЕНИЯМИ ГРАЖДАН
Социальное положение: не установлено
E-mail: person@example.org
Автор: Примеров Пётр Сергеевич [ИИ HANI
Страна: Российская Федерация
Регион: d
Почтовый индекс:
Адрес:
Телефон: +7(900)000 0002
Текст обращения: Прошу рассмотреть вопрос.
Автор: Второй Другой Человек
E-mail: other@example.org
Регион: Другая область
"""

class NewForms(unittest.TestCase):
    def test_web_split_across_pages(self):
        d = fields_from_text(WEB1+'\f'+WEB2+'\f'+PRES)
        self.assertEqual((d['form_type'], d['surname'], d['given_name'],d['patronymic']), ('sk_web','Примерова','Анна','Ивановна'))
        self.assertEqual(d['email'],'Anna.Example@example.org')
        self.assertEqual(d['residence_region'],'Московская область')
        self.assertEqual(d['incident_region'],'Тверская область')
        self.assertEqual(d['occupation'],'Юрист')
        self.assertEqual(d['appeal_id'],'123456')
        self.assertEqual(d['address'],'')
        self.assertEqual(d['postcode'],'')
        self.assertNotIn('phone',d)
        self.assertNotIn('topic',d)
        tree,warnings = build_passport(d,'appeal.pdf',4)
        self.assertEqual(tree.find('document/Author/PrivatePerson/Address').attrib,{'region':'Московская область'})
        self.assertEqual(tree.findtext('document/Author/PrivatePerson/Econtact[@type="п"]'),'Anna.Example@example.org')
        self.assertEqual(tree.find('document').get('pages'),'4')
        self.assertIsNone(tree.find('document').get('annotation'))
        self.assertEqual(tree.findtext('document/RegNumer'),'')
        self.assertIsNone(tree.find('document/Addressee'))
        self.assertTrue(any('Полный почтовый адрес' in w for w in warnings))

    def test_web_no_email_does_not_use_sender_or_body(self):
        d = fields_from_text(WEB1+'\f'+WEB2.replace('Anna.Example@example.org : ; : .',''))
        self.assertEqual(d['email'],'')
        self.assertNotIn('phone',d)

    def test_web_explicit_address(self):
        text = WEB2.replace('ыы ыы -','123456').replace('Почтовый адрес\nЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖЖ','Почтовый адрес\nул. Примерная, д. 1')
        tree,_ = build_passport(fields_from_text(WEB1+'\f'+text),'appeal.pdf',2)
        self.assertEqual(tree.find('document/Author/PrivatePerson/Address').attrib,{'region':'Московская область','postcode':'123456','nontypical':'ул. Примерная, д. 1'})

    def test_president_fields_and_noise(self):
        d = fields_from_text(PRES+'\f'+WEB1+'\f'+WEB2)
        self.assertEqual((d['form_type'],d['surname'],d['given_name'],d['patronymic']),('president_admin','Примеров','Пётр','Сергеевич'))
        self.assertEqual(d['email'],'person@example.org')
        self.assertEqual(d['appeal_id'],'123456')
        self.assertEqual(d['source_date'],'01.11.2026')
        self.assertEqual(d['residence_region'],'')
        self.assertEqual(d['address'],'')
        self.assertEqual(d['phone'],'+7(900)000 0002')
        tree,_ = build_passport(d,'appeal.pdf',3)
        self.assertIsNone(tree.find('document/Author/PrivatePerson/Address'))
        self.assertEqual(tree.findtext('document/Author/PrivatePerson/Econtact[@type="д"]'),'+7(900)000 0002')
        self.assertIsNone(tree.find('document/Addressee'))
        self.assertEqual(tree.findtext('document/RegNumer'),'')

    def test_president_missing_author_does_not_use_body(self):
        d=fields_from_text(PRES.replace('Автор: Примеров Пётр Сергеевич [ИИ HANI','Автор:'))
        self.assertNotIn('surname',d)
        with self.assertRaises(ValueError):
            build_passport(d,'appeal.pdf',1)

    def test_president_address_and_explicit_region(self):
        d=fields_from_text(PRES.replace('Регион: d','Регион: Московская область').replace('Почтовый индекс:\nАдрес:', 'Почтовый индекс: 123456\nАдрес: ул. Примерная, д. 1'))
        tree,_ = build_passport(d,'appeal.pdf',3)
        self.assertEqual(tree.find('document/Author/PrivatePerson/Address').attrib,{'postcode':'123456','region':'Московская область','nontypical':'ул. Примерная, д. 1'})

    def test_form_heading_in_statement_does_not_change_legacy_layout(self):
        d=fields_from_text('Фамилия: Примеров\nИмя: Иван\nТекст обращения: Прошу проверить.\n'+PRES)
        self.assertEqual(d['form_type'],'gvsu_web')

    def test_ocr_does_not_process_embedded_attachments(self):
        for pages, expected_ocr in (([WEB1, WEB2, PRES, PRES],2),([PRES, WEB1, WEB2],1)):
            with self.subTest(expected_ocr=expected_ocr), tempfile.TemporaryDirectory() as td:
                path=pathlib.Path(td)/'scan.pdf'
                with fitz.open() as pdf:
                    for _ in pages:
                        pdf.new_page()
                    pdf.save(path)
                ocr_calls=[]
                def fake_run(args, **kwargs):
                    if '--list-langs' in args:
                        return subprocess.CompletedProcess(args,0,b'List of available languages (2):\nrus\neng\n',b'')
                    index=len(ocr_calls)
                    ocr_calls.append(index)
                    # Tesseract appends a form-feed after each page.
                    return subprocess.CompletedProcess(args,0,(pages[index]+'\f').encode(),b'')
                with patch('pdf_to_xml.subprocess.run',side_effect=fake_run):
                    text,total,methods=extract_pdf(path,dpi=72)
                self.assertEqual(total,len(pages))
                self.assertEqual(len(ocr_calls),expected_ocr)
                self.assertEqual(methods,['ocr']*expected_ocr)
                self.assertEqual(fields_from_text(text)['email'],'Anna.Example@example.org' if expected_ocr==2 else 'person@example.org')

    def test_web_one_page_ends_at_statement(self):
        single=WEB1.split('о Следственный комитет')[0]+WEB2
        self.assertTrue(should_stop_form_ocr([single]))
        self.assertFalse(should_stop_form_ocr([WEB1]))

if __name__ == '__main__':
    unittest.main()
