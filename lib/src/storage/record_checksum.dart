import 'dart:typed_data';

/// The bytes at the start of a Hive record that hold its whole length.
const recordLengthBytes = 4;

const _checksumBytes = 4;

/// No record is shorter.
const shortestRecord = recordLengthBytes + _checksumBytes;

const _allBits = 0xffffffff;
const _polynomial = 0xedb88320;
const _byteValues = 256;
const _bitsInByte = 8;
const _topByteShift = 24;

final Uint32List _table = .fromList(.generate(_byteValues, _tableEntry));

int _tableEntry(int rest, [int bits = _bitsInByte]) =>
    bits == 0 ? rest : _tableEntry(rest.isOdd ? _polynomial ^ (rest >> 1) : rest >> 1, bits - 1);

/// For the top byte of each entry of [_table], which are all different, the place of the entry.
final Uint8List _placeOfTopByte = _places();

Uint8List _places() {
  final places = Uint8List(_table.length);
  for (final (place, entry) in _table.indexed) {
    places[entry >> _topByteShift] = place;
  }
  return places;
}

/// The checksum of the key that a whole Hive record was written with.
///
/// A record ends with a CRC-32 that starts from a checksum of the key. A CRC runs backwards too, so
/// an undamaged record tells the checksum of its key. A damaged one gives a number that no other
/// record gives.
int keyChecksumOf(Uint8List record) {
  final end = record.length - _checksumBytes;
  int state = ByteData.sublistView(record).getUint32(end, .little) ^ _allBits;
  for (int index = end - 1; index >= 0; index--) {
    final place = _placeOfTopByte[state >> _topByteShift];
    state = ((state ^ _table[place]) << _bitsInByte & _allBits) | (place ^ record[index]);
  }
  return state ^ _allBits;
}
