"""
Download property images from MinIO and save them locally

Usage:
    python download_property_images.py <property_id>
    python download_property_images.py 166323035
    python download_property_images.py 166323035 --output ./downloaded_images
"""
import argparse
import os
from pathlib import Path
from minio.error import S3Error
from workers.minio_config import get_minio_client, MINIO_BUCKET


def download_property_images(property_id: str, output_dir: str = "./property_images"):
    """
    Download all images for a property from MinIO

    Args:
        property_id: The property ID (folder name in MinIO)
        output_dir: Directory to save images (default: ./property_images)

    Returns:
        Number of images downloaded
    """
    # Create output directory
    property_dir = Path(output_dir) / property_id
    property_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 80)
    print(f"DOWNLOADING IMAGES FOR PROPERTY {property_id}")
    print("=" * 80)
    print(f"MinIO Bucket: {MINIO_BUCKET}")
    print(f"Output directory: {property_dir}")
    print()

    # Get MinIO client
    try:
        client = get_minio_client()
        print("[OK] Connected to MinIO")
    except Exception as e:
        print(f"[ERROR] Failed to connect to MinIO: {e}")
        return 0

    # Check if bucket exists
    try:
        if not client.bucket_exists(MINIO_BUCKET):
            print(f"[ERROR] Bucket '{MINIO_BUCKET}' does not exist")
            return 0
    except S3Error as e:
        print(f"[ERROR] Failed to check bucket: {e}")
        return 0

    print(f"[OK] Bucket '{MINIO_BUCKET}' exists")
    print()

    # Try different possible prefixes
    # Structure could be: "property_id/" or "properties/property_id/"
    possible_prefixes = [
        f"{property_id}/",
        f"properties/{property_id}/"
    ]

    found_prefix = None
    for prefix in possible_prefixes:
        print(f"Trying prefix: {prefix}")
        try:
            objects = list(client.list_objects(MINIO_BUCKET, prefix=prefix, recursive=True))
            if objects:
                found_prefix = prefix
                print(f"  [OK] Found {len(objects)} objects")
                break
            else:
                print(f"  [SKIP] No objects found")
        except S3Error as e:
            print(f"  [ERROR] {e}")

    if not found_prefix:
        print(f"\n[ERROR] No images found for property {property_id}")
        print("Available prefixes tried:")
        for p in possible_prefixes:
            print(f"  - {p}")
        return 0

    prefix = found_prefix
    print(f"\nUsing prefix: {prefix}")

    try:
        objects = client.list_objects(MINIO_BUCKET, prefix=prefix, recursive=True)

        downloaded_count = 0

        for obj in objects:
            object_name = obj.object_name

            # Get filename from object name (e.g., "166323035/image_0.jpg" -> "image_0.jpg")
            filename = os.path.basename(object_name)
            local_path = property_dir / filename

            print(f"Downloading: {object_name} -> {local_path}")

            try:
                # Download object
                client.fget_object(
                    MINIO_BUCKET,
                    object_name,
                    str(local_path)
                )
                downloaded_count += 1
                print(f"  [OK] Downloaded {filename} ({obj.size} bytes)")
            except S3Error as e:
                print(f"  [ERROR] Failed to download {filename}: {e}")

        print()
        print("=" * 80)
        print(f"DOWNLOAD COMPLETE")
        print("=" * 80)
        print(f"Downloaded: {downloaded_count} images")
        print(f"Saved to: {property_dir}")

        return downloaded_count

    except S3Error as e:
        print(f"[ERROR] Failed to list objects: {e}")
        return 0


def list_all_properties(detailed=False):
    """List all property folders in MinIO"""
    print("=" * 80)
    print("LISTING ALL PROPERTIES IN MINIO")
    print("=" * 80)

    client = get_minio_client()

    try:
        # List all objects in the bucket (recursive to find all files)
        objects = client.list_objects(MINIO_BUCKET, recursive=True)

        property_data = {}  # property_id -> list of files

        for obj in objects:
            # Extract property_id from object name
            # Format: "properties/property_id/0.jpg" or "property_id/image_0.jpg"
            parts = obj.object_name.split('/')

            if len(parts) >= 2:
                # Check if first part is "properties" folder
                if parts[0] == "properties" and len(parts) >= 3:
                    # Format: properties/property_id/file
                    property_id = parts[1]
                    filename = '/'.join(parts[2:])
                else:
                    # Format: property_id/file
                    property_id = parts[0]
                    filename = '/'.join(parts[1:])

                if property_id not in property_data:
                    property_data[property_id] = []

                property_data[property_id].append({
                    'filename': filename,
                    'size': obj.size,
                    'full_path': obj.object_name
                })

        print(f"\nFound {len(property_data)} properties:")
        print()

        for prop_id in sorted(property_data.keys()):
            files = property_data[prop_id]
            print(f"  {prop_id} ({len(files)} images)")

            if detailed:
                for file in files[:5]:  # Show first 5 files
                    size_kb = file['size'] / 1024
                    print(f"    - {file['filename']} ({size_kb:.1f} KB)")
                if len(files) > 5:
                    print(f"    ... and {len(files) - 5} more images")
                print()

        return sorted(property_data.keys())

    except S3Error as e:
        print(f"[ERROR] Failed to list properties: {e}")
        return []


def main():
    parser = argparse.ArgumentParser(
        description='Download property images from MinIO',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Download images for property 166323035
  python download_property_images.py 166323035

  # Download to custom directory
  python download_property_images.py 166323035 --output ./my_images

  # List all available properties
  python download_property_images.py --list
        """
    )

    parser.add_argument(
        'property_id',
        nargs='?',
        help='Property ID to download images for'
    )

    parser.add_argument(
        '--output', '-o',
        default='./property_images',
        help='Output directory (default: ./property_images)'
    )

    parser.add_argument(
        '--list', '-l',
        action='store_true',
        help='List all available properties in MinIO'
    )

    parser.add_argument(
        '--detailed', '-d',
        action='store_true',
        help='Show detailed file information when listing (use with --list)'
    )

    args = parser.parse_args()

    # List properties if requested
    if args.list:
        list_all_properties(detailed=args.detailed)
        return

    # Validate property_id
    if not args.property_id:
        parser.print_help()
        print("\n[ERROR] Please provide a property_id or use --list to see available properties")
        return

    # Download images
    count = download_property_images(args.property_id, args.output)

    if count == 0:
        print("\n[WARNING] No images were downloaded. Check if the property_id is correct.")
        print("Use --list to see available properties.")


if __name__ == "__main__":
    main()
