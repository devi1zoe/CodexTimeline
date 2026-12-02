#!/usr/bin/env python3
"""Export a redacted copy of the existing 14-frame proxy HTML capture.

Uses only the Python standard library. This reads captures; it never runs a
proxy, sends requests, or changes the source HTML or source proxy script.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import html
import json
from pathlib import Path
import re


SPAN = re.compile(r'(<span\b[^>]*>)(.*?)(</span>)', re.DOTALL)
UUID = re.compile(r'\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b', re.I)
OPAQUE_ID = re.compile(r'\b(?:resp|req|call|msg|rs|sess|thr)_[A-Za-z0-9_-]{8,}\b')
SECRET = re.compile(
    r'\bsk-[A-Za-z0-9_-]{12,}|'
    r'\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+'
)
EMAIL = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')
USER_PATH = re.compile(r'[A-Za-z]:\\|/(?:home|Users)/')
IDENTIFIER_KEYS = {
    'id', 'prompt_cache_key', 'safety_identifier', 'user', 'x-models-etag',
    'x-codex-turn-state', 'authorization', 'cookie', 'set-cookie',
    'api_key', 'access_token', 'refresh_token',
}
PRIVATE_METADATA = {'client_metadata', 'internal_chat_message_metadata_passthrough'}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def leaf_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for child in value:
            yield from leaf_strings(child)
    elif isinstance(value, dict):
        for child in value.values():
            yield from leaf_strings(child)


class Redactor:
    def __init__(self):
        self.identifiers = {}
        self.changes = []

    def change(self, path, category):
        self.changes.append({'path': path, 'category': category})

    def identifier(self, value, path):
        if value is None or value == '':
            return value
        # Ordinal pseudonyms preserve equality without publishing a hash of an ID.
        key = json.dumps(value, sort_keys=True, ensure_ascii=False)
        if key not in self.identifiers:
            self.identifiers[key] = f'[REDACTED: ID_{len(self.identifiers) + 1:03d}]'
        self.change(path, 'identifier_or_opaque_state')
        return self.identifiers[key]

    def private_tree(self, value, path, category):
        if isinstance(value, dict):
            return {k: self.private_tree(v, f'{path}/{k}', category) for k, v in value.items()}
        if isinstance(value, list):
            return [self.private_tree(v, f'{path}/{i}', category) for i, v in enumerate(value)]
        if value is None:
            return None
        self.change(path, category)
        return f'[REDACTED: {category}]'

    def walk(self, value, path):
        if isinstance(value, list):
            return [self.walk(v, f'{path}/{i}') for i, v in enumerate(value)]
        if isinstance(value, dict):
            result = {}
            private_message = value.get('role') in ('developer', 'system', 'user')
            for key, child in value.items():
                child_path = f'{path}/{key}'
                lower = key.lower()
                if lower in PRIVATE_METADATA:
                    result[key] = self.private_tree(child, child_path, 'private_metadata')
                elif private_message and key == 'content':
                    # Retain content item type and ordering while omitting message text.
                    result[key] = []
                    for i, item in enumerate(child):
                        if isinstance(item, dict):
                            new_item = {}
                            for field, data in item.items():
                                fp = f'{child_path}/{i}/{field}'
                                if field == 'type':
                                    new_item[field] = data
                                else:
                                    new_item[field] = self.private_tree(data, fp, 'private_message_content')
                            result[key].append(new_item)
                        else:
                            result[key].append(self.private_tree(item, f'{child_path}/{i}', 'private_message_content'))
                elif (lower in IDENTIFIER_KEYS or lower.endswith('_id')) and not isinstance(child, (dict, list)):
                    result[key] = self.identifier(child, child_path)
                elif key == 'metadata' and child:
                    result[key] = self.private_tree(child, child_path, 'private_metadata')
                else:
                    result[key] = self.walk(child, child_path)
            return result
        if isinstance(value, str) and (UUID.search(value) or OPAQUE_ID.search(value) or SECRET.search(value) or EMAIL.search(value) or USER_PATH.search(value)):
            self.change(path, 'private_string')
            return '[REDACTED: private_string]'
        return value

    def frame(self, value, index):
        path = f'/frames/{index}'
        if value.get('type') == 'codex.rate_limits':
            return {
                key: child if key == 'type' else self.private_tree(child, f'{path}/{key}', 'account_limits')
                for key, child in value.items()
            }
        return self.walk(value, path)


def export(source_html: Path, source_script: Path, output_dir: Path):
    source_html = source_html.resolve(strict=True)
    source_script = source_script.resolve(strict=True)
    output_dir = output_dir.resolve()
    destinations = [output_dir / 'console.html', output_dir / 'sample-manifest.json']
    for destination in destinations:
        if destination.resolve() in {source_html, source_script}:
            raise ValueError('Output must not overwrite either source file.')
    original = source_html.read_bytes()
    source = original.decode('utf-8')
    redactor = Redactor()
    frames = []
    exported_frames = []

    def replace(match):
        payload = html.unescape(match.group(2))
        try:
            frame = json.loads(payload)
        except json.JSONDecodeError:
            if UUID.search(payload) or OPAQUE_ID.search(payload) or SECRET.search(payload) or EMAIL.search(payload) or USER_PATH.search(payload):
                raise ValueError('Potentially private non-JSON span; refusing export.')
            return match.group(0)
        if not isinstance(frame, dict) or 'type' not in frame:
            raise ValueError('Unexpected JSON span; refusing an ambiguous export.')
        frames.append(frame)
        public = redactor.frame(frame, len(frames) - 1)
        exported_frames.append(public)
        return match.group(1) + html.escape(json.dumps(public, ensure_ascii=False, indent=2)) + match.group(3)

    public_html = SPAN.sub(replace, source)
    requests = [frame for frame in frames if frame.get('type') == 'response.create']
    completed = [frame for frame in frames if frame.get('type') == 'response.completed']
    if len(frames) != 14 or len(requests) != 2 or len(completed) != 2:
        raise ValueError('This exporter requires the documented 14-frame / two-request capture.')
    if any(frame.get('generate') is not False for frame in requests):
        raise ValueError('Expected both captured requests to have generate=false.')
    if any(frame.get('response', {}).get('output') != [] for frame in completed):
        raise ValueError('Expected both completed responses to have empty output arrays.')
    if len(SPAN.findall(source)) != 70 or len(SPAN.findall(public_html)) != 70:
        raise ValueError('Expected all 70 original spans to be preserved.')
    for frame in exported_frames:
        for value in leaf_strings(frame):
            if UUID.search(value) or OPAQUE_ID.search(value) or SECRET.search(value) or EMAIL.search(value) or USER_PATH.search(value):
                raise ValueError('A potentially private value remains; refusing export.')

    banner = (
        '<aside style="font-family:system-ui,sans-serif;line-height:1.6;'
        'border:1px solid #667;padding:12px;margin-bottom:18px">'
        '<strong>真实抓包的脱敏副本 · 2026-09-17</strong><br>'
        '保留原页面黑底绿／青配色、消息顺序和 14 个 WebSocket 文本帧。'
        '绿色为 Codex 发出，青色为 OpenAI 返回。'
        '私有消息内容、会话标识、不透明状态和账户额度已用 REDACTED 标记替换；'
        '原始文件未改动。<br>'
        '本批两条请求均为 generate=false，完成响应均为 output=[]；'
        '不含天气查询，也不能证明模型完成任务或执行了工具。'
        '页面标题 V3 来自原文件；来源脚本文件名为 proxy_debug_file_v4.py。'
        'bytes 数值保留原始帧记录，脱敏后的文本长度不同。'
        '</aside>'
    )
    if '<pre>' not in public_html:
        raise ValueError('Original preformatted container is missing.')
    public_html = public_html.replace('<pre>', banner + '<pre>', 1)
    public_bytes = public_html.encode('utf-8')
    manifest = {
        'format_version': 1,
        'artifact': 'redacted_existing_capture',
        'capture_directory': source_html.parent.name,
        'source_files': {
            'html': {'name': source_html.name, 'sha256': digest(original)},
            'proxy_script': {'name': source_script.name, 'sha256': digest(source_script.read_bytes())},
        },
        'published_html': {'name': 'console.html', 'sha256': digest(public_bytes)},
        'facts': {
            'frame_count': len(frames),
            'span_count': 70,
            'request_count': len(requests),
            'server_frame_count': len(frames) - len(requests),
            'frame_types_in_original_order': [frame['type'] for frame in frames],
            'request_models': [frame['model'] for frame in requests],
            'all_requests_generate_false': True,
            'completed_response_count': len(completed),
            'all_completed_outputs_empty': True,
            'weather_case': False,
        },
        'redaction': {
            'strategy': 'Stable ordinal ID pseudonyms; explicit placeholders for private content and account values.',
            'original_values_included': False,
            'field_count': len(redactor.changes),
            'counts_by_category': dict(sorted(Counter(c['category'] for c in redactor.changes).items())),
            'fields': redactor.changes,
        },
        'limitations': [
            'This is a redacted derivative, not the unmodified raw capture.',
            'Original byte-count labels describe original frames, not redacted JSON length.',
            'No model task completion or local tool execution is established by this capture.',
        ],
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    destinations[0].write_bytes(public_bytes)
    destinations[1].write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-html', type=Path, required=True)
    parser.add_argument('--source-script', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    manifest = export(args.source_html, args.source_script, args.output_dir)
    print(json.dumps({'frames': manifest['facts']['frame_count'], 'redacted_fields': manifest['redaction']['field_count'], 'published_html_sha256': manifest['published_html']['sha256']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
