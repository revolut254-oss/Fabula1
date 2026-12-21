import argparse
from datetime import date
import tempfile
import shutil
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import fitz
from pdf_to_xml import fields_from_text, address_attributes, build_passport, write_xml, convert, read_profile, extract_pdf, email_value_bbox, replace_email_value, email_from_english_page, tsv_lines, add_stamp, stamp_values, moscow_today, folder_package, assemble_pdf, locate_soffice, image_to_pdf, word_to_pdf

SAMPLE = '''Тема: Сообщение в интернет-приемную
От: sender@example.org
Кому: receiver@example.org
ИНФОРМАЦИЯ О ЗАЯВИТЕЛЕ:
Фамилия: Иванов
Имя: Иван
Отчество: Иванович
Наименование организации: ООО "Пример"
Род занятий (должность): Инженер
Адрес электронной почты: author@example.org
Контактный телефон: +7 900 000 00 00
Почтовый адрес: 123456, Московская обл., Реутов,
 ул. Примерная, д. 1
ID обращения:

Приложение в электронной форме:
Тема обращения: A & B <проверка>
Текст обращения:
Прошу проверить.
Официальный сайт
https://example.org
Стр. 1 из 1
'''

class ConverterTests(unittest.TestCase):
    def test_extract_fields(self):
        data = fields_from_text(SAMPLE)
        self.assertEqual(data['surname'], 'Иванов')
        self.assertEqual(data['given_name'], 'Иван')
        self.assertEqual(data['patronymic'], 'Иванович')
        self.assertEqual(data['email'], 'author@example.org')
        self.assertEqual(data['phone'], '+7 900 000 00 00')
        self.assertEqual(data['appeal_id'], '')
        self.assertEqual(data['attachment'], '')
        self.assertEqual(data['topic'], 'A & B <проверка>')
        self.assertEqual(data['body'], 'Прошу проверить.')
        self.assertEqual(data['address'], '123456, Московская обл., Реутов, ул. Примерная, д. 1')

    def test_ocr_artifacts(self):
        data = fields_from_text(SAMPLE.replace('Имя: Иван', ': Имя: Иван').replace('ID обращения:', 'Ш обращения:'))
        self.assertEqual(data['surname'], 'Иванов')
        self.assertEqual(data['given_name'], 'Иван')
        self.assertNotIn('Ш обращения', data['address'])
        self.assertEqual(data['appeal_id'], '')

    def test_email_repair(self):
        bad = SAMPLE.replace('author@example.org', 'аутор @ ехатр1е.оrд')
        fixed = replace_email_value(bad, 'author@example.org')
        data = fields_from_text(fixed)
        self.assertEqual(data['email'], 'author@example.org')
        self.assertEqual(data['phone'], '+7 900 000 00 00')
        self.assertEqual(fields_from_text(SAMPLE.replace('author@example.org','author @ example.org'))['email'], 'author@example.org')

    def test_email_bbox(self):
        tsv = 'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'
        tsv += '5\t1\t1\t1\t1\t1\t20\t100\t30\t20\t95\tАдрес\n'
        tsv += '5\t1\t1\t1\t1\t2\t55\t100\t70\t20\t95\tэлектронной\n'
        tsv += '5\t1\t1\t1\t1\t3\t130\t100\t45\t20\t95\tпочты:\n'
        tsv += '5\t1\t1\t1\t1\t4\t200\t100\t150\t20\t80\tbad@text.org\n'
        self.assertEqual(email_value_bbox(tsv), (177, 95, 370, 125))

    def test_mixed_alphabet_topic(self):
        data = fields_from_text(SAMPLE.replace('Тема обращения:', 'Tema обращения:'))
        self.assertEqual(data['topic'], 'A & B <проверка>')
        self.assertEqual(data['attachment'], '')
        self.assertEqual(data['email'], 'author@example.org')

    def test_tsv_literal_quotes_and_english_page_fallback(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'
        def row(par, word, x, y, width, value):
            return f'5\t1\t1\t{par}\t1\t{word}\t{x}\t{y}\t{width}\t20\t90\t{value}\n'
        russian = header + row(1,1,20,20,80,'"Не закрытая кавычка') + row(2,1,20,100,30,'Адрес') + row(2,2,55,100,70,'электронной') + row(2,3,130,100,45,'почты:') + row(2,4,200,100,150,'битый@текст.ру')
        english = header + row(1,1,20,20,100,'header@example.org') + row(2,1,200,100,150,'author@example.org')
        self.assertEqual(len(tsv_lines(russian)), 2)
        self.assertEqual(email_value_bbox(russian), (177, 95, 370, 125))
        self.assertEqual(email_from_english_page(russian, english), 'author@example.org')
        # Never choose a different recipient from another line.
        self.assertIsNone(email_from_english_page(russian, header + row(1,1,20,20,100,'header@example.org')))
        self.assertIsNone(email_from_english_page(russian, english + row(2,2,400,100,100,'second@example.org')))

    def test_stamp_defaults_and_profile(self):
        stamp = stamp_values({}, 3, today=date(2026,12,21))
        self.assertEqual(stamp, {'owner':'ГВСУ СК РОССИИ','date':'21.12.2026','number':'00000-00-Ж','consists':'3'})
        p = {'registration':{'regdate':'2026-12-20','number':'TEST-1'},'expansion':{'consists':'3/0'}}
        self.assertEqual(stamp_values(p,3,today=date(2026,12,21))['date'], '21.12.2026')
        self.assertEqual(stamp_values(p,3)['number'], 'TEST-1')
        self.assertEqual(stamp_values(p,3)['consists'], '3')
        self.assertEqual(stamp_values({'stamp':{'date_mode':'blank','consists_mode':'pages'}},3)['consists'],'3')
        self.assertEqual(stamp_values({'stamp':{'date_mode':'blank'}},3,today=date(2026,12,21))['date'],'21.12.2026')

    def test_stamp_first_page_only_and_preserve_original(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d)/'source.pdf', Path(d)/'stamped.pdf'
            with fitz.open() as doc:
                page=doc.new_page(width=594,height=813)
                page.insert_text((20,40),'Original first page')
                doc.new_page().insert_text((20,40),'Original second page')
                doc.save(src)
            original=src.read_bytes()
            profile={'registration':{'regdate':'2026-12-21','number':'TEST-1'},'expansion':{'consists':'2/0'}}
            add_stamp(src,dst,profile,2)
            self.assertEqual(src.read_bytes(),original)
            with fitz.open(dst) as doc:
                self.assertEqual(len(doc),2)
                self.assertIn('ГВСУ СК РОССИИ', doc[0].get_text())
                self.assertIn('TEST-1', doc[0].get_text())
                self.assertIn(moscow_today().strftime('%d.%m.%Y'), doc[0].get_text())
                self.assertIn('Original first page', doc[0].get_text())
                self.assertNotIn('ГВСУ СК РОССИИ', doc[1].get_text())
                b=doc[0].search_for('ГВСУ СК РОССИИ')[0]
                self.assertLess(b.x0, 150)
                self.assertGreater(b.y0, 700)

    def test_stamp_declines_overlapping_content(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst=Path(d)/'source.pdf',Path(d)/'stamped.pdf'
            with fitz.open() as doc:
                page=doc.new_page(width=594,height=813)
                page.draw_rect(fitz.Rect(0,690,300,813),color=(0,0,0),fill=(0,0,0))
                doc.save(src)
            with self.assertRaisesRegex(ValueError,'свободного места'):
                add_stamp(src,dst,{},1)
            self.assertFalse(dst.exists())

    def test_stamped_package(self):
        with tempfile.TemporaryDirectory() as d:
            directory=Path(d); pdf=directory/'source.pdf'
            with fitz.open() as doc:
                doc.new_page();doc.save(pdf)
            text=directory/'recognized.txt';text.write_text(SAMPLE,encoding='utf-8')
            args=argparse.Namespace(text=text,no_stamp=False)
            profile={'registration':{'regdate':'2026-12-21','number':'TEST-1'},'expansion':{'consists':'1/0'}}
            path,_=convert(pdf,directory/'out',args,profile)
            with fitz.open(path.parent/pdf.name) as doc:
                self.assertIn('TEST-1',doc[0].get_text())
                self.assertIn('Состав: 1',doc[0].get_text())
            self.assertEqual(ET.parse(path).findtext('document/RegNumer'),'TEST-1')
            report=__import__('json').loads((directory/'out/source.review.json').read_text())
            self.assertEqual(report['stamp']['number'],'TEST-1')

    def test_folder_named_appeal_and_attachment_order(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            for name in ['Обращение.pdf','Приложение_10.pdf','Приложение_2.jpg','Приложение_1.docx','.DS_Store']:
                (folder/name).touch()
            main, attachments = folder_package(folder)
            self.assertEqual(main.name,'Обращение.pdf')
            self.assertEqual([x.name for x in attachments],['Приложение_1.docx','Приложение_2.jpg','Приложение_10.pdf'])
            self.assertEqual(folder_package(folder,'Приложение_10.pdf')[0].name,'Приложение_10.pdf')
            (folder/'unknown.exe').touch()
            with self.assertRaisesRegex(ValueError,'Неподдерживаемые'):
                folder_package(folder)

    def test_ambiguous_pdf_requires_selection(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            (folder/'a.pdf').touch(); (folder/'b.pdf').touch()
            with self.assertRaisesRegex(ValueError,'несколько PDF'):
                folder_package(folder)
            self.assertEqual(folder_package(folder,'a.pdf')[0].name,'a.pdf')

    def test_bundle_extracts_only_main_and_merges_all_pages(self):
        from PIL import Image
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); folder=root/'appeal_bundle'; folder.mkdir()
            main=folder/'Обращение.pdf'; extra=folder/'Приложение_02.pdf'; img=folder/'Приложение_01.jpg'
            with fitz.open() as doc:
                doc.new_page().insert_text((20,40),'Main appeal');doc.save(main)
            with fitz.open() as doc:
                doc.new_page().insert_text((20,40),'Attachment first page')
                doc.new_page().insert_text((20,40),'Attachment second page');doc.save(extra)
            Image.new('RGB',(800,600),(235,240,245)).save(img,quality=95)
            before={p.name:p.read_bytes() for p in folder.iterdir()}
            appeal, attachments=folder_package(folder)
            args=argparse.Namespace(text=None,tesseract='tesseract',lang='rus+eng',dpi=300,psm=6,no_stamp=False)
            with patch('pdf_to_xml.extract_pdf',return_value=(SAMPLE,1,['mock_ocr'])) as recognized:
                path,_=convert(appeal,root/'out',args,{},attachments=attachments,package_name=folder.name)
                self.assertEqual(recognized.call_count,1)
                self.assertEqual(recognized.call_args.args[0],main)
            self.assertEqual(sorted(x.name for x in path.parent.iterdir()),['passport.xml','Обращение.pdf'])
            self.assertEqual(ET.parse(path).find('document').get('pages'),'4')
            self.assertEqual(ET.parse(path).findtext('document/RegNumer'),'')
            self.assertEqual(ET.parse(path).find('Expansion/File[@type="1"]').get('name'),'Обращение.pdf')
            with fitz.open(path.parent/main.name) as doc:
                self.assertEqual(len(doc),4)
                self.assertIn('00000-00-Ж',doc[0].get_text())
                self.assertIn('Состав: 4',doc[0].get_text())
                self.assertTrue(doc[1].get_images())
                self.assertIn('Attachment first page',doc[2].get_text())
                self.assertIn('Attachment second page',doc[3].get_text())
                self.assertFalse(any('ГВСУ СК РОССИИ' in p.get_text() for p in list(doc)[1:]))
            self.assertEqual(before,{p.name:p.read_bytes() for p in folder.iterdir()})

    def test_word_attachment_conversion(self):
        try:
            locate_soffice()
            from docx import Document
        except (RuntimeError,ImportError):
            self.skipTest('LibreOffice or fixture generator unavailable')
        with tempfile.TemporaryDirectory() as d:
            directory=Path(d); src=directory/'attachment.docx'; dst=directory/'attachment.pdf'
            doc=Document();doc.add_heading('Test Word attachment',level=1);doc.add_paragraph('Second file contents.');doc.save(src)
            word_to_pdf(src,dst)
            with fitz.open(dst) as pdf:
                self.assertEqual(len(pdf),1)
                self.assertIn('Test Word attachment',pdf[0].get_text())

    def test_address(self):
        self.assertEqual(address_attributes('123456, Московская обл., Реутов, ул. Примерная, д. 1'), {'postcode':'123456', 'region':'Московская обл.', 'settlement':'Реутов', 'nontypical':'ул. Примерная, д. 1'})
        self.assertEqual(address_attributes('ул. Примерная, 1'), {'nontypical':'ул. Примерная, 1'})

    def test_safe_xml(self):
        tree, warnings = build_passport(fields_from_text(SAMPLE), 'source.pdf', 2)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'passport.xml'
            write_xml(tree, path)
            self.assertTrue(path.read_bytes().startswith(b'\xff\xfe'))
            root = ET.parse(path).getroot()
            self.assertIn('encoding="UTF-16"', path.read_text(encoding='utf-16').splitlines()[0])
            self.assertEqual(root.findtext('document/Author/PrivatePerson/Name'), 'Иванов Иван Иванович')
            self.assertEqual(root.find('document').get('annotation'), 'A & B <проверка>')
            self.assertEqual(root.find('document').get('pages'), '2')
            self.assertEqual(root.findtext('document/Author/PrivatePerson/Econtact[@type="п"]'), 'author@example.org')
            self.assertIsNone(root.find('header').get('msg_id'))
            self.assertEqual(root.findtext('document/RegNumer'), '')
            self.assertIsNone(root.find('document/Addressee'))
            self.assertEqual(root.find('Expansion/File[@type="1"]').get('name'), 'source.pdf')
            self.assertTrue(warnings)

    def test_profile(self):
        profile = {'header':{'msg_id':'123'}, 'document':{'idnumber':'321'}, 'registration':{'number':'TEST-1','regdate':'2026-01-01'}, 'addressee':{'shortname':'Тест','email':'target@example.org'}, 'expansion':{'consists':'1'}}
        tree, _ = build_passport(fields_from_text(SAMPLE), 'source.pdf', 1, profile)
        self.assertEqual(tree.find('header').get('msg_id'), '123')
        self.assertEqual(tree.findtext('document/RegNumer'), 'TEST-1')
        self.assertEqual(tree.findtext('document/Addressee/Organization/Econtact'), 'target@example.org')
        self.assertEqual(tree.find('Expansion/RC').get('consists'), '1')

    def test_missing_person(self):
        with self.assertRaises(ValueError):
            build_passport({'given_name':'Иван'}, 'source.pdf', 1)

    def test_invalid_contact_not_copied(self):
        data = fields_from_text(SAMPLE)
        data['email'] = 'bad email'
        data['phone'] = 'unknown'
        tree, warnings = build_passport(data, 'source.pdf', 1)
        self.assertEqual(tree.findall('document/Author/PrivatePerson/Econtact'), [])
        self.assertTrue(any('Телефон' in w for w in warnings))

    def test_text_layer(self):
        with tempfile.TemporaryDirectory() as d:
            pdf = Path(d)/'native.pdf'
            sentence = 'This is a searchable text PDF. ' * 6
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_textbox(fitz.Rect(20, 20, 575, 300), sentence, fontsize=11)
                doc.save(pdf)
            result, count, methods = extract_pdf(pdf, executable='no-such-tesseract')
            self.assertEqual(count, 1)
            self.assertEqual(methods, ['text'])
            self.assertIn('searchable text PDF', result)

    @unittest.skipUnless(shutil.which('tesseract'), 'Tesseract not installed')
    def test_ocr_engine_english(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            pdf = directory/'scan.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=180)
                page.insert_text((25, 70), 'TEST DOCUMENT', fontsize=28)
                pix = page.get_pixmap(dpi=200, alpha=False)
                image = pix.tobytes('png')
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=180)
                page.insert_image(page.rect, stream=image)
                doc.save(pdf)
            result, count, methods = extract_pdf(pdf, language='eng', dpi=200)
            self.assertEqual(count, 1)
            self.assertEqual(methods, ['ocr'])
            self.assertIn('TEST DOCUMENT', result)

    def test_packaging(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            pdf = directory/'source.pdf'
            with fitz.open() as doc:
                doc.new_page()
                doc.save(pdf)
            transcription = directory/'text.txt'
            transcription.write_text(SAMPLE, encoding='utf-8')
            args = argparse.Namespace(text=transcription, no_stamp=True)
            path, _ = convert(pdf, directory/'out', args, {})
            self.assertEqual(path.parent.joinpath(pdf.name).read_bytes(), pdf.read_bytes())
            self.assertTrue((directory/'out/source.review.json').is_file())
            self.assertEqual(ET.parse(path).find('document').get('pages'), '1')
            with self.assertRaises(FileExistsError):
                convert(pdf, directory/'out', args, {})

if __name__ == '__main__':
    unittest.main()
